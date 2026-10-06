"""Measured, advisory frame flags. Never select stars or exclude FITS files."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from astropy.io import fits


FRAME_CHECKS_VERSION = 2


def _single_pixel_warning(data: np.ndarray, finite: np.ndarray) -> str | None:
    """Flag suspicious morphology, not scientific validity or confirmed hot pixels.

    Measure up to 20 bright, isolated local maxima in the original pixels. A
    peak is single-pixel dominated when at least 95% of its positive local
    background-subtracted 3x3 signal is in its center. Require eight peaks and
    an 80% majority so one cosmic ray, a bright star, or sparse noise cannot
    flag a whole frame. Undersampled real stars can also satisfy this test.
    """
    data = np.asarray(data)
    if data.ndim != 2 or min(data.shape) < 7:
        return None
    background = float(np.median(finite))
    noise = float(1.4826 * np.median(np.abs(finite.astype(float) - background)))
    noise = max(noise, np.finfo(float).eps * max(1., abs(background)) * 32)
    center = data[3:-3, 3:-3]
    peaks = np.isfinite(center) & (center > background + 8 * noise)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                peaks &= center > data[3+dy:data.shape[0]-3+dy, 3+dx:data.shape[1]-3+dx]
    ys, xs = np.nonzero(peaks)
    if len(xs) < 8:
        return None
    values = center[ys, xs]
    indices = np.argpartition(values, -20)[-20:] if len(xs) > 20 else np.arange(len(xs))
    measured = single_pixel = 0
    for index in indices:
        x, y = int(xs[index])+3, int(ys[index])+3
        patch = np.asarray(data[y-3:y+4, x-3:x+4], dtype=float)
        if not np.isfinite(patch).all():
            continue
        border = np.concatenate((patch[0], patch[-1], patch[1:-1, 0], patch[1:-1, -1]))
        excess = np.maximum(patch[2:5, 2:5] - np.median(border), 0)
        total = float(excess.sum())
        if total > 0:
            measured += 1
            single_pixel += bool(excess[1, 1] / total >= 0.95)
    if measured >= 8 and single_pixel / measured >= 0.8:
        return (f"Single-pixel detections dominate ({single_pixel}/{measured} bright peaks); "
                "star field unverified. Possible hot pixels or undersampling.")
    return None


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
    else:
        warning = _single_pixel_warning(data, finite)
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
    if review.get("frame_checks_version") == FRAME_CHECKS_VERSION and all("warning" in frame for frame in review["frames"]):
        return review
    path = dataset.parent / "frame-checks.json"
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        saved = {}
    warnings = saved.get("warnings", {}) if isinstance(saved, dict) else {}
    names = {frame["path"] for frame in review["frames"]}
    if (not isinstance(saved, dict) or saved.get("revision") != revision or saved.get("version") != FRAME_CHECKS_VERSION
            or not isinstance(warnings, dict) or set(warnings) != names
            or any(value is not None and not isinstance(value, str) for value in warnings.values())):
        warnings = {frame["path"]: None if frame.get("error") else frame_warning(dataset / frame["path"])
                    for frame in review["frames"]}
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"version": FRAME_CHECKS_VERSION, "revision": revision, "warnings": warnings}))
        temporary.replace(path)
    return {**review, "frame_checks_version": FRAME_CHECKS_VERSION,
            "frames": [{**frame, "warning": warnings[frame["path"]]}
                                 for frame in review["frames"]]}
