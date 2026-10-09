"""Display-only FITS pixels and public catalog lookup, never photometry."""
import base64
import io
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
from astropy.visualization import ImageNormalize, ZScaleInterval
from PIL import Image

from .calibration import calibrate_reference, calibration_inventory, read_image
from .reference_context import reference_context
from .frame_checks import image_statistics
from .color_camera import identification_pixels, bayer_pattern


def _image_statistics(data: np.ndarray, _header: fits.Header) -> dict:
    return image_statistics(data)


def _image_preview(file: Path) -> dict:
    data, header = read_image(file)
    data = identification_pixels(data, header)
    finite = data[np.isfinite(data)]
    if not finite.size:
        raise ValueError("The FITS image contains no finite pixels.")
    statistics = _image_statistics(data, header)
    normalizer = ImageNormalize(data, interval=ZScaleInterval())
    normalized = np.zeros_like(data) if statistics["constant"] else np.clip(normalizer(data), 0, 1)
    buffer = io.BytesIO()
    Image.fromarray(np.flipud(np.asarray(np.nan_to_num(normalized) * 255, dtype=np.uint8))).save(buffer, format="PNG")
    low, high = statistics["minimum"], statistics["maximum"]
    return {"width": data.shape[1], "height": data.shape[0], **statistics,
            "image": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode(),
            "pixels": {"encoding": "base64", "dtype": "float64-le", "data": base64.b64encode(data.astype("<f8").tobytes()).decode()},
            "histogram": {"counts": [int(finite.size)] if statistics["constant"] else np.histogram(finite, bins=128, range=(low, high))[0].tolist(), "minimum": low, "maximum": high},
            "auto_limits": [low, high] if statistics["constant"] else [float(normalizer.vmin), float(normalizer.vmax)],
            "fits_header": header.tostring(sep="\n", endcard=True, padding=False),
            "mean": float(finite.mean()), "unit": str(header.get("BUNIT", "")).strip(),
            "color_processing": f"{bayer_pattern(header)} → green channel (bilinear)" if bayer_pattern(header) else None}


def frame_pixels(dataset: Path, reference: dict) -> dict:
    return {**_image_preview(dataset / reference["reference_file"]), "file": reference["reference_file"],
            "index": reference["files"].index(reference["reference_file"]), "frame_review_revision": reference["revision"],
            "calibration": calibration_inventory(dataset, reference)}


def calibrated_selection_preview(dataset: Path, reference: dict | None = None, *, prepared: dict | None = None) -> dict:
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
        report = json.loads((cache / "report.json").read_text())
        if {name: value for name, value in report.items() if name != "frame_review_revision"} != {name: value for name, value in prepared.items() if name != "frame_review_revision"}:
            raise ValueError("Frame calibration changed. Reload its review.")
        report["frame_review_revision"] = review["revision"]
        file = dataset / review["reference_file"] if report.get("unchanged_pixels") else cache / "reference.fits"
    return {**_image_preview(file), "file": review["reference_file"], "index": review["files"].index(review["reference_file"]),
            "frame_review_revision": review["revision"], "calibration": report}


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
        query = "select ra,dec from pscomppars where lower(pl_name) = '" + planet_name.strip().lower().replace("'", "''") + "'"
        url = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?" + urllib.parse.urlencode({"query": query, "format": "json"})
        with urllib.request.urlopen(url, timeout=8) as response:
            rows = json.load(response)
        if not isinstance(rows, list) or len(rows) != 1:
            return {}
        ra, dec = float(rows[0]["ra"]), float(rows[0]["dec"])
        if not np.isfinite([ra, dec]).all() or not 0 <= ra < 360 or not -90 <= dec <= 90:
            return {}
        position = SkyCoord(ra, dec, unit=u.deg)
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
