"""Measured, advisory frame flags. Never select stars or exclude FITS files."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from astropy.io import fits


def image_statistics(data: np.ndarray) -> dict:
    finite = np.asarray(data)[np.isfinite(data)]
    if not finite.size:
        return {"minimum": None, "maximum": None, "constant": False, "maximum_percent": 0,
                "warning": "No finite image pixels.", "overexposed_percent": None}
    low, high = float(finite.min()), float(finite.max())
    maximum_percent = float(np.count_nonzero(finite == high) / finite.size * 100)
    warning = None
    if low == high:
        warning = "All finite pixels have the same value; no star field is visible."
    elif maximum_percent >= 95:
        warning = f"{maximum_percent:.1f}% of finite pixels share the image's maximum value; check the star field."
    # An observed peak is not a detector saturation limit. EXOTIC 4.3.1 does
    # not provide the later saturation helpers used by the older review UI.
    return {"minimum": low, "maximum": high, "constant": low == high,
            "maximum_percent": maximum_percent, "warning": warning, "overexposed_percent": None}


def frame_warning(file: Path) -> str | None:
    try:
        with fits.open(file, memmap=False) as hdus:
            hdu = next((item for item in hdus if item.header.get("NAXIS") == 2), None)
            if hdu is None:
                return "Image is not two-dimensional."
            if hdu.header["NAXIS1"] * hdu.header["NAXIS2"] > 16_000_000:
                return "Automatic pixel check unavailable: image exceeds the 16-million-pixel preview limit."
            return image_statistics(hdu.data)["warning"]
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        return "Automatic pixel check could not read this FITS image."


def add_cached_frame_warnings(dataset: Path, review: dict, revision: str) -> dict:
    """Enrich pre-existing reviews without rewriting their identity or inputs.

    New uploads already have these flags from inspection. Old ready jobs are
    checked once, with only derived warnings cached beside the original review.
    The caller serializes cache writes with the preview lock.
    """
    if all("warning" in frame for frame in review["frames"]):
        return review
    path = dataset.parent / "frame-checks.json"
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        saved = {}
    warnings = saved.get("warnings", {}) if isinstance(saved, dict) else {}
    names = {frame["path"] for frame in review["frames"]}
    if (not isinstance(saved, dict) or saved.get("revision") != revision or saved.get("version") != 1
            or not isinstance(warnings, dict) or set(warnings) != names
            or any(value is not None and not isinstance(value, str) for value in warnings.values())):
        warnings = {frame["path"]: None if frame.get("error") else frame_warning(dataset / frame["path"])
                    for frame in review["frames"]}
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"version": 1, "revision": revision, "warnings": warnings}))
        temporary.replace(path)
    return {**review, "frames": [{**frame, "warning": frame.get("warning", warnings[frame["path"]])}
                                 for frame in review["frames"]]}
