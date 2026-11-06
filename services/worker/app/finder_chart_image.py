"""Finder-chart images drawn from AAVSO's comparison sequence over DSS2 Red.

AAVSO's VSP JSON API (target position, sequence id and labelled comparison
stars) keeps answering when its chart-image renderer cannot plot a field, so
the image is drawn here from that same sequence over a DSS2 Red sky image.
"""
from __future__ import annotations

import hashlib
import io
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import warnings
from pathlib import Path

import numpy as np

VERSION = 1
# The AAVSO "D"-scale field and orientation used by the plate-solve guides.
FIELD_ARCMIN = 56.44
PIXELS = 900
CACHE_SECONDS = 7 * 86400
CACHE_FILES = 400
MAX_DOWNLOAD = 48 * 1024**2
TARGET_COLOR = "#d62728"
COMPARISON_COLOR = "#1f5fbf"

_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}
_render = threading.Lock()


class FinderChartTargetError(ValueError):
    """The planet name cannot identify a catalog target."""


class FinderChartUnavailable(RuntimeError):
    """A catalog or sky survey did not answer."""


def finder_chart_png(planet_name: str, cache: Path | None = None) -> bytes:
    from .catalog_targets import planet_host
    planet = planet_name.strip()
    host = planet_host(planet) if len(planet) <= 80 else None
    if not host:
        raise FinderChartTargetError("Enter the complete planet name.")
    key = hashlib.sha256(f"{VERSION}\0{planet.lower()}".encode()).hexdigest()[:32]
    path = cache / f"{key}.png" if cache else None
    with _guard:
        lock = _locks.setdefault(key, threading.Lock())
    # Concurrent viewers of one target share a single survey download.
    with lock:
        try:
            if path and time.time() - path.stat().st_mtime < CACHE_SECONDS:
                return path.read_bytes()
        except OSError:
            pass
        image, complete = _draw(host, planet)
        # Without AAVSO labels the chart is still useful, but draw it again
        # next time so the comparison sequence appears once AAVSO recovers.
        if path and complete:
            _store(path, image)
        return image


def _draw(host: str, planet: str) -> tuple[bytes, bool]:
    from .preview import aavso_reference_chart
    chart = aavso_reference_chart(host, planet)
    if chart.get("ra") is None or chart.get("dec") is None:
        raise FinderChartUnavailable("Target coordinates unavailable. Try again.")
    target = _position(chart["ra"], chart["dec"])
    stars = []
    for row in chart.get("photometry") or []:
        try:
            label = re.sub(r"[^0-9A-Za-z.+-]", "", str(row["label"]))[:8]
            stars.append((_position(row["ra"], row["dec"]), label))
        except (KeyError, TypeError, ValueError):
            continue
    data, wcs = _sky_image(target)
    with _render:
        image = _plot(data, wcs, target, stars)
    return image, chart.get("comparison_catalog_state") == "ready"


def _position(ra, dec):
    from astropy.coordinates import SkyCoord
    import astropy.units as u
    if isinstance(ra, str) and ":" in ra:
        return SkyCoord(ra, dec, unit=(u.hourangle, u.deg))
    return SkyCoord(float(ra), float(dec), unit=u.deg)


def _survey_urls(target) -> list[str]:
    ra, dec = f"{target.ra.deg:.6f}", f"{target.dec.deg:+.6f}"
    return [
        "https://skyview.gsfc.nasa.gov/cgi-bin/images?" + urllib.parse.urlencode({
            "Survey": "DSS2 Red", "Position": f"{ra},{dec}", "Coordinates": "J2000", "Projection": "Tan",
            "Size": f"{FIELD_ARCMIN / 60:.6f}", "Pixels": PIXELS, "Return": "FITS"}),
        "https://archive.stsci.edu/cgi-bin/dss_search?" + urllib.parse.urlencode({
            "v": "poss2ukstu_red", "r": ra, "d": dec, "e": "J2000", "h": FIELD_ARCMIN, "w": FIELD_ARCMIN, "f": "fits"}),
    ]


def _sky_image(target):
    from astropy.io import fits
    from astropy.wcs import WCS, FITSFixedWarning
    for url in _survey_urls(target):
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
            step = max(1, -(-max(data.shape) // PIXELS))
            if step > 1:
                rows, columns = data.shape[0] // step * step, data.shape[1] // step * step
                data = data[:rows, :columns].reshape(rows // step, step, columns // step, step).mean(axis=(1, 3))
                wcs = wcs[::step, ::step]
            return data, wcs
        except (OSError, ValueError, TypeError, IndexError):
            continue
    raise FinderChartUnavailable("Sky survey image unavailable. Try again.")


def _plot(data, wcs, target, stars) -> bytes:
    import astropy.units as u
    from astropy.visualization import AsinhStretch, AsymmetricPercentileInterval, ImageNormalize
    from astropy.visualization.wcsaxes import add_scalebar
    from matplotlib import patheffects
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from PIL import Image

    rows, columns = data.shape
    figure = Figure(figsize=(6, 6), dpi=150)
    axes = figure.add_axes((0, 0, 1, 1), projection=wcs)
    finite = np.where(np.isfinite(data), data, np.nanmedian(data))
    # Dark stars on a white sky, sized by brightness like a printed chart.
    axes.imshow(finite, cmap="gray_r", origin="lower", interpolation="nearest",
                norm=ImageNormalize(finite, interval=AsymmetricPercentileInterval(25, 99.7), stretch=AsinhStretch(0.2)))
    # Match the AAVSO chart orientation used here: north down, east left.
    axes.set_xlim(-0.5, columns - 0.5)
    axes.set_ylim(rows - 0.5, -0.5)
    for coordinate in axes.coords:
        coordinate.set_ticks_visible(False)
        coordinate.set_ticklabel_visible(False)
        coordinate.set_axislabel("")
    outline = [patheffects.withStroke(linewidth=4, foreground="white")]
    # Comparison stars stay visible where they sit under the target crosshair.
    x, y = wcs.world_to_pixel(target)
    gap, arm = columns * 0.012, columns * 0.03
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        axes.plot([x + dx * gap, x + dx * (gap + arm)], [y + dy * gap, y + dy * (gap + arm)],
                  color=TARGET_COLOR, linewidth=2.4, solid_capstyle="butt", path_effects=outline, zorder=3)
    for position, label in stars:
        x, y = wcs.world_to_pixel(position)
        if not (0 <= x < columns and 0 <= y < rows):
            continue
        axes.scatter([x], [y], s=150, facecolors="none", edgecolors=COMPARISON_COLOR, linewidths=1.6,
                     path_effects=outline, zorder=4)
        if label:
            axes.annotate(label, (x, y), xytext=(9, 0), textcoords="offset points", color=COMPARISON_COLOR,
                          fontsize=11, fontweight="bold", va="center", path_effects=outline, zorder=5)
    add_scalebar(axes, 10 * u.arcmin, label="10'", corner="bottom right", color="black",
                 fontproperties={"size": 11, "weight": "bold"}, size_vertical=1)
    canvas = FigureCanvasAgg(figure)
    canvas.draw()
    # A small palette keeps the labelled chart lossless at a fraction of RGBA size.
    pixels = Image.fromarray(np.asarray(canvas.buffer_rgba())[..., :3])
    buffer = io.BytesIO()
    pixels.quantize(colors=128, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE).save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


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
