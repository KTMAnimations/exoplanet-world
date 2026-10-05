"""Display-only FITS pixels and public catalog lookup, never photometry."""
import base64
import io
import json
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
from astropy.io import fits
from astropy.visualization import ImageNormalize, ZScaleInterval
from PIL import Image

from .calibration import calibrate_reference, calibration_inventory, read_image
from .reference_context import reference_context


def _image_statistics(data: np.ndarray, _header: fits.Header) -> dict:
    finite = data[np.isfinite(data)]
    if not finite.size:
        raise ValueError("The FITS image contains no finite pixels.")
    low, high = float(finite.min()), float(finite.max())
    return {"minimum": low, "maximum": high, "constant": low == high,
            "maximum_percent": float(np.count_nonzero(finite == high) / finite.size * 100),
            "warning": "All finite pixels have the same value; no star field is visible." if low == high else None,
            "overexposed_percent": None}


def _image_preview(file: Path) -> dict:
    data, header = read_image(file)
    statistics = _image_statistics(data, header)
    finite = data[np.isfinite(data)]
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
            "mean": float(finite.mean()), "unit": str(header.get("BUNIT", "")).strip()}


def frame_pixels(dataset: Path, reference: dict) -> dict:
    return {**_image_preview(dataset / reference["reference_file"]), "file": reference["reference_file"],
            "index": reference["files"].index(reference["reference_file"]), "frame_review_revision": reference["revision"],
            "calibration": calibration_inventory(dataset, reference)}


def calibrated_selection_preview(dataset: Path, reference: dict | None = None) -> dict:
    review = reference or reference_context(dataset)
    file, report = calibrate_reference(dataset, review)
    return {**_image_preview(file), "file": review["reference_file"], "index": review["files"].index(review["reference_file"]),
            "frame_review_revision": review["revision"], "calibration": report}


def reference_chart(dataset: Path, host: str) -> dict:
    # Use the user's chosen host, never the uncorrected FITS OBJECT header.
    path = dataset.parent / "reference-chart.json"
    if path.exists():
        cached = json.loads(path.read_text())
        if cached.get("host") == host:
            return cached.get("chart", {})
    params = {"star": host, "scale": "D", "orientation": "CCD", "fov": 56.44,
              "maglimit": 15, "resolution": 150, "north": "down", "east": "left", "format": "json"}
    try:
        with urllib.request.urlopen("https://apps.aavso.org/vsp/api/chart/?" + urllib.parse.urlencode(params), timeout=15) as response:
            chart = json.load(response)
        if isinstance(chart, dict):
            path.write_text(json.dumps({"host": host, "chart": chart}))
            return chart
    except (OSError, ValueError):
        pass
    return {}
