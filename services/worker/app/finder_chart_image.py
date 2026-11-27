"""Finder-chart images drawn from AAVSO's comparison sequence over DSS2 Red.

AAVSO's VSP JSON API (target position, sequence id and labelled comparison
stars) keeps answering when its chart-image renderer cannot plot a field, so
the image is drawn here from that same sequence over a DSS2 Red sky image.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import warnings
from collections import OrderedDict
from pathlib import Path
from weakref import WeakValueDictionary

import numpy as np

from .image_orientation import CHART_PIXELS

VERSION = 5
# Preserve the AAVSO D-scale field when matching the detector axes.
FIELD_ARCMIN = 56.44
PIXELS = CHART_PIXELS
# A square rotated by 45 degrees spans its diagonal. Keep the same sampling
# when requesting that margin so the displayed field retains its resolution.
SURVEY_PIXELS = math.ceil(PIXELS * math.sqrt(2))
CACHE_SECONDS = 7 * 86400
CACHE_FILES = 400
MAX_DOWNLOAD = 48 * 1024**2
TARGET_COLOR = "#d62728"
COMPARISON_COLOR = "#1f5fbf"
MARKER_AREA = 100  # points squared
LABEL_POINTS = 8.5
# Label positions tried around each star, nearest first (display axes, y up).
LABEL_DIRECTIONS = ((1, 0), (-1, 0), (0.7, 0.7), (0.7, -0.7), (-0.7, 0.7), (-0.7, -0.7), (0, 1), (0, -1))

_guard = threading.Lock()
_locks = WeakValueDictionary()
_fields = OrderedDict()
_render = threading.Lock()


class FinderChartTargetError(ValueError):
    """The planet name cannot identify a catalog target."""


class FinderChartUnavailable(RuntimeError):
    """A catalog or sky survey did not answer."""


def finder_chart_png(planet_name: str, cache: Path | None = None, orientation: str | None = None, field: str | None = None) -> bytes:
    from .catalog_targets import planet_host
    planet = planet_name.strip()
    host = planet_host(planet) if len(planet) <= 80 else None
    if not host:
        raise FinderChartTargetError("Enter the complete planet name.")
    matrix = _chart_matrix(orientation)
    base, _, projection = (field or "").partition("|")
    footprint = _chart_field(base if field is not None else None, orientation)
    detector = _chart_projection(projection) if projection else None
    key = hashlib.sha256(f"{VERSION}\0{planet.lower()}\0{footprint}\0{projection}".encode() + matrix.tobytes()).hexdigest()[:32]
    path = cache / f"{key}.png" if cache else None
    with _guard:
        lock = _locks.setdefault(planet.lower(), threading.Lock())
    # Concurrent viewers of one target share a single survey download.
    with lock:
        try:
            if path and time.time() - path.stat().st_mtime < CACHE_SECONDS:
                return path.read_bytes()
        except OSError:
            pass
        image, complete = _draw(host, planet, matrix, cache, footprint, detector)
        # Without AAVSO labels the chart is still useful, but draw it again
        # next time so the comparison sequence appears once AAVSO recovers.
        if path and complete:
            _store(path, image)
        return image


def _chart_matrix(orientation):
    if orientation is None:
        return np.diag([-1., -1.])  # Standard chart: north down, east left.
    try:
        if len(orientation) > 50:
            raise ValueError
        matrix = np.array([float(value) for value in orientation.split(",")]).reshape(2, 2)
        if not np.isfinite(matrix).all() or np.max(np.abs(matrix)) != 1 or abs(np.linalg.det(matrix)) < 0.01:
            raise ValueError
        return np.round(matrix, 3) + 0.
    except (ValueError, TypeError):
        raise FinderChartTargetError("Invalid finder chart orientation.") from None


def _chart_field(value, orientation):
    if value is None:
        return None
    try:
        if not orientation or len(value) > 80:
            raise ValueError
        ra, dec, width, height = map(float, value.split(","))
        if not (0 <= ra < 360 and -90 <= dec <= 90 and .1 <= width <= 60 and .1 <= height <= 60
                and .1 <= width / height <= 10):
            raise ValueError
        return ra, dec, width, height
    except (TypeError, ValueError):
        raise FinderChartTargetError("Invalid finder chart field.") from None


def _chart_projection(encoded):
    """Read only the bounded celestial projection cards produced for a SIP solve."""
    from astropy.io.fits import Header
    from astropy.wcs import WCS
    try:
        if len(encoded) > 3500:
            raise ValueError
        cards = json.loads(encoded)
        required = {"NAXIS1", "NAXIS2", "RADESYS", "CRPIX1", "CRPIX2", "CRVAL1", "CRVAL2",
                    "CD1_1", "CD1_2", "CD2_1", "CD2_2", "A_ORDER", "B_ORDER"}
        if not isinstance(cards, dict) or not required <= cards.keys() or cards["RADESYS"] not in ("FK5", "ICRS"):
            raise ValueError
        if not all(type(cards[k]) is int and 1 <= cards[k] <= CHART_PIXELS for k in ("NAXIS1", "NAXIS2")):
            raise ValueError
        if not all(type(cards[k]) is int and 2 <= cards[k] <= 5 for k in ("A_ORDER", "B_ORDER")):
            raise ValueError
        for k, value in cards.items():
            if k == "RADESYS":
                continue
            if (k not in required and k != "EQUINOX" and not re.fullmatch(r"[AB]_[0-5]_[0-5]", k)
                    or type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 1e7):
                raise ValueError
        header = Header({"NAXIS": 2, "CTYPE1": "RA---TAN-SIP", "CTYPE2": "DEC--TAN-SIP", **cards})
        return WCS(header)
    except (ValueError, TypeError, ArithmeticError, RuntimeError):
        raise FinderChartTargetError("Invalid detector projection.") from None


def _draw(host: str, planet: str, matrix, cache, footprint, detector) -> tuple[bytes, bool]:
    # Dithers share a DSS download. Rounding the survey centre to 0.01°
    # adds at most 0.3 arcmin per axis; pad both edges of the detector diagonal.
    survey = ((round(footprint[0], 2) % 360, round(footprint[1], 2), math.ceil(math.hypot(*footprint[2:])) + 1)
              if footprint else None)
    field_key = (cache, planet.lower(), survey)
    with _guard:
        field = _fields.get(field_key)
    if not field or field[0] <= time.monotonic():
        data, wcs, target, stars, complete = _catalog_field(host, planet, survey)
        if cache and complete:
            with _guard:
                _fields[field_key] = (time.monotonic() + 300, data, wcs, target, stars)
                _fields.move_to_end(field_key)
                if len(_fields) > 4:
                    _fields.popitem(last=False)
    else:
        _, data, wcs, target, stars = field
        complete = True
    center = _position(*footprint[:2]) if footprint else target
    size = footprint[2:] if footprint else (FIELD_ARCMIN, FIELD_ARCMIN)
    data, wcs = _orient_field(data, wcs, center, matrix, size, detector)
    with _render:
        return _plot(data, wcs, target, stars, size[0]), complete


def _catalog_field(host, planet, survey):
    from .preview import aavso_reference_chart
    chart = aavso_reference_chart(host, planet)
    if chart.get("ra") is None or chart.get("dec") is None:
        raise FinderChartUnavailable("Target coordinates unavailable. Try again.")
    # The plates predate today's sky: mark a fast-moving host where the plate shows it.
    motion = chart.get("proper_motion")
    if motion and math.hypot(motion["pmra"], motion["pmdec"]) > 50:
        from .preview import position_at
        chart = position_at(chart, _plate_year(_position(chart["ra"], chart["dec"])))
    target = _position(chart["ra"], chart["dec"])
    stars = []
    for row in chart.get("photometry") or []:
        try:
            label = re.sub(r"[^0-9A-Za-z.+-]", "", str(row["label"]))[:8]
            stars.append((_position(row["ra"], row["dec"]), label))
        except (KeyError, TypeError, ValueError):
            continue
    data, wcs = _sky_image(_position(*survey[:2]), survey[2]) if survey else _sky_image(target)
    return data, wcs, target, stars, chart.get("comparison_catalog_state") == "ready"


def _orient_field(data, survey_wcs, target, matrix, size=(FIELD_ARCMIN, FIELD_ARCMIN), detector=None):
    from astropy.wcs import WCS
    from astropy.wcs.utils import pixel_to_pixel
    from scipy.ndimage import map_coordinates

    if detector is None:
        chart = WCS(naxis=2)
        chart.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        chart.wcs.crval = [target.icrs.ra.deg, target.icrs.dec.deg]
        axes = np.linalg.norm(matrix, axis=0)
        aspect = np.array(size) / axes
        width, height = np.maximum(1, np.round(PIXELS * aspect / max(aspect))).astype(int)
        chart.wcs.crpix = [(width + 1) / 2, (height + 1) / 2]
        chart.wcs.cd = matrix / axes * (np.array(size) / [width, height] / 60)
    else:
        chart = detector
        width, height = chart.pixel_shape
    pixels = np.empty((height, width), dtype=np.float32)
    for start in range(0, height, 128):
        region = pixels[start:start + 128]
        y, x = np.indices(region.shape, dtype=float)
        sx, sy = pixel_to_pixel(chart, survey_wcs, x, y + start)
        map_coordinates(data, [sy, sx], output=region, order=1, cval=np.nan)
    return pixels, chart


def _position(ra, dec):
    from astropy.coordinates import SkyCoord
    import astropy.units as u
    if isinstance(ra, str) and ":" in ra:
        return SkyCoord(ra, dec, unit=(u.hourangle, u.deg))
    return SkyCoord(float(ra), float(dec), unit=u.deg)


def _survey_urls(target, span) -> list[str]:
    ra, dec = f"{target.ra.deg:.6f}", f"{target.dec.deg:+.6f}"
    # The STScI DSS extraction service accepts at most 60 arcminutes per side.
    dss_span = min(span, 60.)
    return [
        "https://skyview.gsfc.nasa.gov/cgi-bin/images?" + urllib.parse.urlencode({
            "Survey": "DSS2 Red", "Position": f"{ra},{dec}", "Coordinates": "J2000", "Projection": "Tan",
            "Size": f"{span / 60:.6f}", "Pixels": SURVEY_PIXELS, "Return": "FITS"}),
        "https://archive.stsci.edu/cgi-bin/dss_search?" + urllib.parse.urlencode({
            "v": "poss2ukstu_red", "r": ra, "d": dec, "e": "J2000", "h": dss_span, "w": dss_span, "f": "fits"}),
    ]


def _plate_year(target) -> float:
    """When the survey plate was exposed, from STScI's cutout header; SkyView omits the date."""
    from astropy.io import fits
    from astropy.time import Time
    url = "https://archive.stsci.edu/cgi-bin/dss_search?" + urllib.parse.urlencode({
        "v": "poss2ukstu_red", "r": f"{target.ra.deg:.6f}", "d": f"{target.dec.deg:+.6f}", "e": "J2000", "h": 1, "w": 1, "f": "fits"})
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            header = fits.getheader(io.BytesIO(response.read(MAX_DOWNLOAD)))
        year = float(Time(str(header["DATE-OBS"])).jyear)
        if 1970 < year < 2010:
            return year
    except Exception:
        pass
    return 1993.  # middle of the second-generation red survey


def _sky_image(target, span=FIELD_ARCMIN * SURVEY_PIXELS / PIXELS):
    from astropy.io import fits
    from astropy.wcs import WCS, FITSFixedWarning
    for url in _survey_urls(target, span):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                content = response.read(MAX_DOWNLOAD + 1)
            if len(content) > MAX_DOWNLOAD:
                continue
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FITSFixedWarning)
                with fits.open(io.BytesIO(content)) as hdul:
                    data = np.asarray(hdul[0].data, dtype=np.float32)
                    wcs = WCS(hdul[0].header).celestial
            if data.ndim != 2 or min(data.shape) < 64 or not wcs.has_celestial or not np.isfinite(data).any():
                continue
            # The STScI cutout is native plate resolution; bin it to the chart size.
            step = max(1, -(-max(data.shape) // SURVEY_PIXELS))
            if step > 1:
                rows, columns = data.shape[0] // step * step, data.shape[1] // step * step
                data = data[:rows, :columns].reshape(rows // step, step, columns // step, step).mean(axis=(1, 3))
                wcs = wcs[::step, ::step]
            return data, wcs
        except (OSError, ValueError, TypeError, IndexError):
            continue
    raise FinderChartUnavailable("Sky survey image unavailable. Try again.")


def _plot(data, wcs, target, stars, field_width) -> bytes:
    import astropy.units as u
    from astropy.visualization import AsinhStretch, AsymmetricPercentileInterval, ImageNormalize
    from astropy.visualization.wcsaxes import add_scalebar
    from matplotlib import patheffects
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.font_manager import FontProperties
    from matplotlib.transforms import IdentityTransform
    from PIL import Image

    rows, columns = data.shape
    figure = Figure(figsize=(columns / 150, rows / 150), dpi=150)
    axes = figure.add_axes((0, 0, 1, 1), projection=wcs)
    finite = np.where(np.isfinite(data), data, np.nanmedian(data))
    # Dark stars on a white sky, sized by brightness like a printed chart.
    axes.imshow(np.ma.masked_invalid(data), cmap="gray_r", origin="lower", interpolation="nearest",
                norm=ImageNormalize(finite, interval=AsymmetricPercentileInterval(25, 99.7), stretch=AsinhStretch(0.2)))
    # Both this chart and the FITS viewer display increasing pixel Y upward.
    axes.set_xlim(-0.5, columns - 0.5)
    axes.set_ylim(-0.5, rows - 0.5)
    for coordinate in axes.coords:
        coordinate.set_ticks_visible(False)
        coordinate.set_ticklabel_visible(False)
        coordinate.set_axislabel("")
    canvas = FigureCanvasAgg(figure)
    outline = [patheffects.withStroke(linewidth=2.5, foreground="white")]
    display = axes.transData.transform
    obstacles = []
    # Comparison stars stay visible where they sit under the target crosshair.
    x, y = wcs.world_to_pixel(target)
    bar_corner = "bottom left" if x > columns / 2 and y < rows / 4 else "bottom right"
    gap, arm = columns * 0.012, columns * 0.03
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        ends = [(x + dx * gap, y + dy * gap), (x + dx * (gap + arm), y + dy * (gap + arm))]
        axes.plot(*zip(*ends), color=TARGET_COLOR, linewidth=1.8, solid_capstyle="butt", path_effects=outline, zorder=3)
        (x0, y0), (x1, y1) = display(ends)
        obstacles.append((min(x0, x1) - 3, min(y0, y1) - 3, max(x0, x1) + 3, max(y0, y1) + 3))
    markers = []
    for position, label in stars:
        x, y = wcs.world_to_pixel(position)
        if 0 <= x < columns and 0 <= y < rows:
            markers.append((*display((x, y)), label))
    radius = math.sqrt(MARKER_AREA) / 2 * figure.dpi / 72
    axes.scatter([display_x for display_x, _, _ in markers], [display_y for _, display_y, _ in markers],
                 transform=IdentityTransform(), s=MARKER_AREA, facecolors="none", edgecolors=COMPARISON_COLOR,
                 linewidths=1.2, path_effects=outline, zorder=4)
    font = FontProperties(size=LABEL_POINTS)
    for left, bottom, label in _label_positions(markers, obstacles, radius, figure.bbox.width, figure.bbox.height,
                                                 lambda text: canvas.get_renderer().get_text_width_height_descent(text, font, ismath=False)[:2]):
        axes.text(left, bottom, label, transform=IdentityTransform(), fontproperties=font, color=COMPARISON_COLOR,
                  ha="left", va="bottom", path_effects=outline, zorder=5)
    scale = max(value for value in (.01, .02, .05, .1, .2, .5, 1, 2, 5, 10) if value <= field_width / 4)
    add_scalebar(axes, scale * u.arcmin, label=f"{scale:g}′", corner=bar_corner, color="black",
                 fontproperties={"size": LABEL_POINTS}, size_vertical=1)
    canvas.draw()
    # A small palette keeps the labelled chart lossless at a fraction of RGBA size.
    pixels = Image.fromarray(np.asarray(canvas.buffer_rgba())[..., :3])
    buffer = io.BytesIO()
    pixels.quantize(colors=128, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE).save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _label_positions(markers, obstacles, radius, width, height, measure):
    """Lower-left corners that keep each label beside its star and off other marks."""
    def overlap(first, second):
        return (max(0., min(first[2], second[2]) - max(first[0], second[0]))
                * max(0., min(first[3], second[3]) - max(first[1], second[1])))

    circles = [(x - radius - 1, y - radius - 1, x + radius + 1, y + radius + 1) for x, y, _ in markers]
    placed, labels = [], []
    # Stars in crowded groups choose first, while their surroundings are free.
    crowding = [sum(math.hypot(x - other_x, y - other_y) < 80 for other_x, other_y, _ in markers) for x, y, _ in markers]
    for index in sorted((index for index, marker in enumerate(markers) if marker[2]), key=lambda index: -crowding[index]):
        x, y, label = markers[index]
        text_width, text_height = measure(label)
        others = [*obstacles, *labels, *(circle for other, circle in enumerate(circles) if other != index)]
        best = None
        for step, distance in enumerate((radius + 2, radius + 12)):
            for rank, (dx, dy) in enumerate(LABEL_DIRECTIONS):
                left = x + dx * distance - (text_width if dx < 0 else 0 if dx > 0 else text_width / 2)
                bottom = y + dy * distance - (text_height if dy < 0 else 0 if dy > 0 else text_height / 2)
                box = (left - 1.5, bottom - 1.5, left + text_width + 1.5, bottom + text_height + 1.5)
                outside = text_height * (max(0, -box[0]) + max(0, box[2] - width)) + text_width * (max(0, -box[1]) + max(0, box[3] - height))
                cost = sum(overlap(box, other) for other in others) + 10 * outside + rank + 40 * step
                if best is None or cost < best[0]:
                    best = (cost, left, bottom, box)
        labels.append(best[3])
        placed.append((best[1], best[2], label))
    return placed


def _store(path: Path, image: bytes) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
        partial.write_bytes(image)
        partial.replace(path)
        charts = sorted(path.parent.glob("*.png"), key=lambda item: item.stat().st_mtime)
        for stale in charts[:max(0, len(charts) - CACHE_FILES)]:
            stale.unlink(missing_ok=True)
    except OSError:
        pass
