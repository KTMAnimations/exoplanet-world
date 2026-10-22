"""Display-only FITS pixels and public catalog lookup, never photometry."""
import base64
import json
import re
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
from .catalog_targets import resolve_planet_coordinates
from .display_limits import auto_display_limits
from .image_analysis import ImageAnalysis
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


def _pixel_preview(data: np.ndarray, header: fits.Header, *, max_size: int | None = None, statistics: dict | None = None, analysis=None) -> dict:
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
    # Compact playback is display-only. Float32 halves transfer size while
    # retaining far more precision than the 8-bit canvas. Scientific selection
    # and full detail still receive the original float64 pixels and statistics.
    dtype = "<f4" if max_size and max(abs(low), abs(high)) <= np.finfo(np.float32).max else "<f8"
    return {"width": pixels.shape[1], "height": pixels.shape[0], **statistics, **sampling,
            "pixels": {"encoding": "base64", "dtype": "float32-le" if dtype == "<f4" else "float64-le", "data": base64.b64encode(pixels.astype(dtype).tobytes()).decode()},
            "histogram": {"counts": [int(finite.size)] if statistics["constant"] else np.histogram(finite, bins=128, range=(low, high))[0].tolist(), "minimum": low, "maximum": high},
            "auto_limits": auto_limits,
            "fits_header": header.tostring(sep="\n", endcard=True, padding=False),
            "mean": float(finite.mean()), "unit": str(header.get("BUNIT", "")).strip(),
            "color_processing": f"{bayer_pattern(header)} → green channel (bilinear)" if bayer_pattern(header) else None}


def warm_lco_preview(file: Path, cache_root: Path, data: np.ndarray, header: fits.Header, statistics: dict, *, analysis=None):
    # Background screening already decoded and BPM-masked these exact pixels.
    # Keep only the display overview, never another full-sized FITS image.
    path = preview_cache_path(cache_root, file, True, 512)
    if read_preview(path) is None:
        save_preview(path, _pixel_preview(data, header, max_size=512, statistics=statistics, analysis=analysis))


def _image_preview(file: Path, *, calibrated: bool = False, max_size: int | None = None, cache_root: Path | None = None) -> dict:
    path = preview_cache_path(cache_root, file, calibrated, max_size) if cache_root is not None and max_size else None
    cached = read_preview(path) if path is not None else None
    if cached is not None:
        return cached
    data, header = read_image(file, calibrated=calibrated)
    payload = _pixel_preview(identification_pixels(data, header), header, max_size=max_size)
    if path is not None:
        save_preview(path, payload)
    return payload


def frame_pixels(dataset: Path, reference: dict, *, max_size: int | None = None) -> dict:
    return {**_image_preview(dataset / reference["reference_file"], max_size=max_size, cache_root=dataset.parent / "preview-calibration"), "file": reference["reference_file"],
            "index": reference["files"].index(reference["reference_file"]), "frame_review_revision": reference["revision"],
            "calibration": calibration_inventory(dataset, reference)}


def calibrated_selection_preview(dataset: Path, reference: dict | None = None, *, prepared: dict | None = None, max_size: int | None = None) -> dict:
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
    return {**_image_preview(file, calibrated=True, max_size=max_size, cache_root=dataset.parent / "preview-calibration"), "file": review["reference_file"], "index": review["files"].index(review["reference_file"]),
            "frame_review_revision": review["revision"], "calibration": report}


def reference_position(dataset: Path, planet_name: str, *, timeout_seconds: float = 2) -> dict:
    """A bounded pointing hint, independent of comparison catalog availability."""
    try:
        cached = json.loads((dataset.parent / "reference-chart.json").read_text())
        if cached.get("planet_name") == planet_name:
            chart = cached["chart"]
            coordinate = SkyCoord(chart["ra"], chart["dec"], unit=(
                u.hourangle if isinstance(chart["ra"], str) and ":" in chart["ra"] else u.deg, u.deg))
            if np.isfinite([coordinate.ra.deg, coordinate.dec.deg]).all():
                return {"ra": float(coordinate.ra.deg), "dec": float(coordinate.dec.deg)}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    try:
        target = resolve_planet_coordinates(planet_name, timeout_seconds=timeout_seconds)
        return {"ra": target["ra"], "dec": target["dec"]} if target else {}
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
                if chart.get("ra") is not None and chart.get("dec") is not None and chart.get("comparison_catalog_state") != "unavailable":
                    return chart
        except (OSError, ValueError, AttributeError):
            pass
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
            path.write_text(json.dumps({"host": host, "planet_name": planet_name, "chart": chart}))
            return chart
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
                    path.write_text(json.dumps({"host": host, "planet_name": planet_name, "chart": chart}))
                    return chart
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
                path.write_text(json.dumps({"host": host, "planet_name": planet_name, "chart": chart}))
                return chart
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return target
    except (OSError, ValueError, TypeError, KeyError):
        return {}
