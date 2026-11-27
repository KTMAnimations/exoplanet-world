"""Display-only FITS pixels and public catalog lookup, never photometry."""
import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
from astropy.io import fits
from astropy.coordinates import SkyCoord
import astropy.units as u

from .calibration import calibrate_reference, calibration_inventory, read_image
from .reference_context import reference_context
from .frame_checks import image_statistics
from .color_camera import identification_pixels, bayer_pattern
from .catalog_targets import planet_proper_motion, resolve_planet_coordinates
from .display_limits import auto_display_limits
from .image_analysis import ImageAnalysis
from .image_orientation import image_chart_geometry
from .image_preview_cache import preview_cache_path, read_preview, save_preview


def _image_statistics(data: np.ndarray, _header: fits.Header, *, analysis=None) -> dict:
    return image_statistics(data, analysis=analysis)


def _overview_pixels(data: np.ndarray, stride: int) -> np.ndarray:
    """Average finite pixels in each display block, including partial edges."""
    if stride == 1:
        return data
    rows, columns = np.arange(0, data.shape[0], stride), np.arange(0, data.shape[1], stride)
    valid = np.isfinite(data)
    # Sum within each contiguous row first; the second pass visits a smaller
    # array. Only the display overview changes summation order.
    sums = np.add.reduceat(np.add.reduceat(np.where(valid, data, 0.), columns, axis=1), rows, axis=0)
    counts = np.add.reduceat(np.add.reduceat(valid, columns, axis=1), rows, axis=0)
    return np.divide(sums, counts, out=np.full(sums.shape, np.nan), where=counts > 0)


def _encoded_pixels(pixels, *, overview=False, lossless_full=True):
    original = np.asarray(pixels, dtype='<f8')
    if not overview and not lossless_full:
        return {'encoding': 'base64', 'dtype': 'float64-le', 'data': base64.b64encode(original.tobytes()).decode()}
    with np.errstate(over='ignore', invalid='ignore'):
        compact = original.astype('<f4')
        # Full-detail transport is lossless, including signed zero and NaN
        # payloads. Keep float64 whenever any bit cannot make the round trip.
        exact = overview or np.array_equal(compact.astype('<f8').view('<u8'), original.view('<u8'))
    encoded = compact if exact else original
    return {'encoding': 'base64', 'dtype': 'float32-le' if exact else 'float64-le',
            'data': base64.b64encode(encoded.tobytes()).decode()}


_DISPLAY_METADATA = ('minimum', 'maximum', 'constant', 'maximum_percent', 'warning', 'overexposed_percent', 'chart_orientation', 'chart_field', 'chart_nominal',
                     'histogram', 'auto_limits', 'fits_header', 'mean', 'unit', 'color_processing')


def _pixel_preview(data: np.ndarray, header: fits.Header, *, max_size: int | None = None, statistics: dict | None = None, analysis=None,
                   metadata: dict | None = None, lossless_full: bool = False) -> dict:
    if metadata is not None and not max_size:
        return {'width': data.shape[1], 'height': data.shape[0], **metadata, 'pixels': _encoded_pixels(data, lossless_full=lossless_full)}
    analysis = analysis or ImageAnalysis(data)
    finite = analysis.finite
    if not finite.size:
        raise ValueError("The FITS image contains no finite pixels.")
    statistics = statistics if statistics is not None else _image_statistics(data, header, analysis=analysis)
    low, high = statistics["minimum"], statistics["maximum"]
    auto_limits = auto_display_limits(data, analysis=analysis)
    stride = max(1, int(np.ceil(max(data.shape) / max_size))) if max_size else 1
    pixels = _overview_pixels(data, stride)
    sampling = {"resolution": "preview", "sample_method": "mean", "sample_stride": stride,
                "source_width": data.shape[1], "source_height": data.shape[0]} if max_size else {}
    # Only block-averaged playback may round values. Full detail must reproduce
    # the original float64 values exactly after the browser decodes them.
    overview = bool(max_size and max(abs(low), abs(high)) <= np.finfo(np.float32).max)
    return {"width": pixels.shape[1], "height": pixels.shape[0], **statistics, **sampling,
            "pixels": _encoded_pixels(pixels, overview=overview, lossless_full=lossless_full),
            "histogram": {"counts": [int(finite.size)] if statistics["constant"] else np.histogram(finite, bins=128, range=(low, high))[0].tolist(), "minimum": low, "maximum": high},
            "auto_limits": auto_limits,
            "fits_header": header.tostring(sep="\n", endcard=True, padding=False),
            **image_chart_geometry(header, data.shape[1], data.shape[0]),
            "mean": float(finite.mean()), "unit": str(header.get("BUNIT", "")).strip(),
            "color_processing": f"{bayer_pattern(header)} → green channel (bilinear)" if bayer_pattern(header) else None}


def warm_lco_preview(file: Path, cache_root: Path, data: np.ndarray, header: fits.Header, statistics: dict, *, analysis=None):
    # Background screening already decoded and BPM-masked these exact pixels.
    # Keep only the display overview, never another full-sized FITS image.
    path = preview_cache_path(cache_root, file, True, 512)
    if read_preview(path) is None:
        save_preview(path, _pixel_preview(data, header, max_size=512, statistics=statistics, analysis=analysis))


def _image_preview(file: Path, *, calibrated: bool = False, max_size: int | None = None, cache_root: Path | None = None,
                   lossless_full: bool = False) -> dict:
    path = preview_cache_path(cache_root, file, calibrated, max_size) if cache_root is not None and max_size else None
    cached = read_preview(path) if path is not None else None
    if cached is not None:
        return cached
    # A prepared overview carries statistics of the full original image, not
    # its averaged display blocks. Reuse them for full detail while continuing
    # to decode every original pixel. Exact file identity invalidates reuse.
    overview_path = preview_cache_path(cache_root, file, calibrated, 512) if cache_root is not None and not max_size else None
    overview = read_preview(overview_path) if overview_path is not None else None
    data, header = read_image(file, calibrated=calibrated)
    metadata = None
    if (overview is not None and all(key in overview for key in _DISPLAY_METADATA)
            and (overview.get('source_height'), overview.get('source_width')) == data.shape
            and preview_cache_path(cache_root, file, calibrated, 512) == overview_path):
        metadata = {key: overview[key] for key in _DISPLAY_METADATA}
    payload = _pixel_preview(identification_pixels(data, header), header, max_size=max_size, metadata=metadata, lossless_full=lossless_full)
    if path is not None:
        save_preview(path, payload)
    return payload


def frame_pixels(dataset: Path, reference: dict, *, max_size: int | None = None, lossless_full: bool = False) -> dict:
    return {**_image_preview(dataset / reference["reference_file"], max_size=max_size, cache_root=dataset.parent / "preview-calibration", lossless_full=lossless_full), "file": reference["reference_file"],
            "index": reference["files"].index(reference["reference_file"]), "frame_review_revision": reference["revision"],
            "calibration": calibration_inventory(dataset, reference)}


def calibrated_selection_preview(dataset: Path, reference: dict | None = None, *, prepared: dict | None = None, max_size: int | None = None,
                                  lossless_full: bool = False) -> dict:
    review = reference or reference_context(dataset)
    if prepared is None:
        file, report = calibrate_reference(dataset, review)
    else:
        # Preparation already content-identified these immutable upload files.
        # Do not hash the entire calibration inventory again on every seek.
        key = prepared.get("cache_key", "")
        if not re.fullmatch(r"[a-f0-9]{64}", key) or prepared.get("reference_file") != review["reference_file"] or prepared.get("frame_review_revision") != review["revision"]:
            raise ValueError("Frame calibration changed. Reload its review.")
        cache = dataset.parent / "preview-calibration" / key
        if not (cache / "report.json").is_file() or (not prepared.get("on_demand") and not prepared.get("unchanged_pixels") and not (cache / "reference.fits").is_file()):
            # Eviction is allowed; regenerate the exact content-addressed pixels.
            # The existing comparison below still rejects changed calibration.
            _, report = calibrate_reference(dataset, review)
        else:
            report = json.loads((cache / "report.json").read_text())
        if {name: value for name, value in report.items() if name != "frame_review_revision"} != {name: value for name, value in prepared.items() if name != "frame_review_revision"}:
            raise ValueError("Frame calibration changed. Reload its review.")
        report["frame_review_revision"] = review["revision"]
        file = dataset / review["reference_file"] if report.get("on_demand") or report.get("unchanged_pixels") else cache / "reference.fits"
    return {**_image_preview(file, calibrated=True, max_size=max_size, cache_root=dataset.parent / "preview-calibration", lossless_full=lossless_full), "file": review["reference_file"], "index": review["files"].index(review["reference_file"]),
            "frame_review_revision": review["revision"], "calibration": report}


# AAVSO lists positions for epoch 2000; NASA's composite table uses Gaia's 2015.5.
AAVSO_EPOCH, NASA_EPOCH = 2000., 2015.5


def _with_motion(chart: dict, planet_name, epoch: float) -> dict:
    """Record the host's proper motion beside a catalog position; absent when NASA cannot be asked."""
    if planet_name:
        try:
            motion = planet_proper_motion(planet_name)
            chart["proper_motion"] = {**motion, "epoch": epoch} if motion else None
        except (OSError, ValueError, TypeError, KeyError):
            pass
    return chart


def position_at(chart: dict, year) -> dict:
    """The catalog target moved to a Julian year. TRAPPIST-1 drifts 1 arcsecond a year."""
    if year is None or "proper_motion" not in chart or chart.get("ra") is None or chart.get("dec") is None:
        return chart
    motion = chart["proper_motion"]
    if not motion:
        return {**chart, "position_epoch": float(year)}
    sexagesimal = isinstance(chart["ra"], str) and ":" in chart["ra"]
    start = SkyCoord(chart["ra"], chart["dec"], unit=(u.hourangle if sexagesimal else u.deg, u.deg))
    elapsed = float(year) - motion["epoch"]
    dec = start.dec.deg + motion["pmdec"] * elapsed / 3_600_000
    ra = (start.ra.deg + motion["pmra"] * elapsed / (3_600_000 * max(.0001, np.cos(np.radians(start.dec.deg))))) % 360
    if not np.isfinite([ra, dec]).all() or abs(dec) > 90:
        return chart
    if sexagesimal:
        moved = SkyCoord(ra, dec, unit=u.deg)
        ra = moved.ra.to_string(unit=u.hourangle, sep=":", precision=3)
        dec = moved.dec.to_string(unit=u.deg, sep=":", precision=2, alwayssign=True)
    return {**chart, "ra": ra, "dec": dec, "position_epoch": float(year)}


def observation_year(dataset: Path):
    """Julian year of the reference frame, or None when its header has no usable date."""
    from astropy.time import Time
    try:
        # The frame review records each frame's time, including for Local observations whose pixels stay in the browser.
        for frame in json.loads((dataset.parent / "observation-review.json").read_text())["frames"]:
            if frame.get("observed_at"):
                year = float(Time(str(frame["observed_at"])).jyear)
                if 1900 < year < 2200:
                    return year
                break
    except Exception:
        pass
    try:
        from astropy.io import fits
        from .reference_context import reference_context
        with fits.open(dataset / reference_context(dataset)["reference_file"]) as hdul:
            for hdu in hdul:
                if hdu.header.get("DATE-OBS"):
                    year = float(Time(str(hdu.header["DATE-OBS"])).jyear)
                    return year if 1900 < year < 2200 else None
    except Exception:
        pass
    return None


def _bare(position: dict) -> dict:
    return {key: position[key] for key in ("ra", "dec", "position_epoch") if key in position}


def reference_position(dataset: Path, planet_name: str, *, timeout_seconds: float = 2) -> dict:
    """A bounded pointing hint, independent of comparison catalog availability."""
    try:
        cached = json.loads((dataset.parent / "reference-chart.json").read_text())
        if cached.get("planet_name") == planet_name:
            chart = cached["chart"]
            coordinate = SkyCoord(chart["ra"], chart["dec"], unit=(
                u.hourangle if isinstance(chart["ra"], str) and ":" in chart["ra"] else u.deg, u.deg))
            if np.isfinite([coordinate.ra.deg, coordinate.dec.deg]).all():
                return _bare(position_at({"ra": float(coordinate.ra.deg), "dec": float(coordinate.dec.deg),
                                          **({"proper_motion": chart["proper_motion"]} if "proper_motion" in chart else {})},
                                         observation_year(dataset)))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    try:
        target = resolve_planet_coordinates(planet_name, timeout_seconds=timeout_seconds)
        if not target:
            return {}
        return _bare(position_at(_with_motion({"ra": target["ra"], "dec": target["dec"]}, target["planet_name"], NASA_EPOCH),
                                 observation_year(dataset)))
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {}


def reference_chart(dataset: Path, host: str, planet_name: str | None = None) -> dict:
    # Resolve the exact chosen planet; never invent a suffix or use FITS pointing.
    path = dataset.parent / "reference-chart.json"
    if path.exists():
        try:
            cached = json.loads(path.read_text())
            if cached.get("host") == host and cached.get("planet_name") == planet_name:
                chart = cached.get("chart", {})
                # Ask NASA for the motion again an hour after a failed lookup.
                if (chart.get("ra") is not None and chart.get("dec") is not None and chart.get("comparison_catalog_state") != "unavailable"
                        and ("proper_motion" in chart or time.time() - cached.get("motion_checked_at", 0) < 3600)):
                    return position_at(chart, observation_year(dataset))
        except (OSError, ValueError, AttributeError):
            pass
    chart = aavso_reference_chart(host, planet_name)
    if chart.get("comparison_catalog_state") == "ready":
        try:
            path.write_text(json.dumps({"host": host, "planet_name": planet_name, "chart": chart, "motion_checked_at": time.time()}))
        except OSError:
            pass
    return position_at(chart, observation_year(dataset))


def aavso_reference_chart(host: str, planet_name: str | None = None) -> dict:
    """AAVSO's comparison sequence for the chosen target, without caching."""
    params = {"star": host, "scale": "D", "orientation": "CCD", "fov": 56.44,
              "maglimit": 15, "resolution": 150, "north": "down", "east": "left", "format": "json"}

    def request_chart():
        with urllib.request.urlopen("https://apps.aavso.org/vsp/api/chart/?" + urllib.parse.urlencode(params), timeout=8) as response:
            return json.load(response)

    # An unavailable VSP service must not discard a NASA-resolved target.
    # Solvers determine WCS; these independent catalogs identify sky positions.
    try:
        chart = request_chart()
        if isinstance(chart, dict) and chart.get("ra") is not None and chart.get("dec") is not None:
            chart["comparison_catalog_state"] = "ready"
            return _with_motion(chart, planet_name, AAVSO_EPOCH)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    if not planet_name:
        return {}
    try:
        coordinates = resolve_planet_coordinates(planet_name)
        if coordinates is None:
            return {}
        canonical_host = coordinates.get("host_name") or re.sub(r" [b-z]$", "", coordinates["planet_name"])
        if canonical_host != coordinates["planet_name"] and canonical_host != host:
            params["star"] = canonical_host
            try:
                chart = request_chart()
                if isinstance(chart, dict) and chart.get("ra") is not None and chart.get("dec") is not None:
                    chart["comparison_catalog_state"] = "ready"
                    return _with_motion(chart, coordinates["planet_name"], AAVSO_EPOCH)
            except (OSError, ValueError, TypeError, KeyError):
                pass
        position = SkyCoord(coordinates["ra"], coordinates["dec"], unit=u.deg)
        params.pop("star")
        params.update(ra=position.ra.to_string(unit=u.hourangle, sep=":", precision=3),
                      dec=position.dec.to_string(unit=u.deg, sep=":", precision=3, alwayssign=True), title=host)
        target = {"ra": params["ra"], "dec": params["dec"], "photometry": [],
                  "target_catalog": "NASA Exoplanet Archive", "comparison_catalog_state": "unavailable"}
        try:
            chart = request_chart()
            if isinstance(chart, dict) and isinstance(chart.get("photometry"), list):
                chart.update(ra=params["ra"], dec=params["dec"], target_catalog="NASA Exoplanet Archive", comparison_catalog_state="ready")
                return _with_motion(chart, coordinates["planet_name"], NASA_EPOCH)
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return _with_motion(target, coordinates["planet_name"], NASA_EPOCH)
    except (OSError, ValueError, TypeError, KeyError):
        return {}
