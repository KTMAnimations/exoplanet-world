"""Measured, advisory frame flags. Never select stars or exclude FITS files."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from astropy.io import fits

from .image_analysis import ImageAnalysis


FRAME_CHECKS_VERSION = 3


def _sparse_peak_indices(data, center, peaks):
    """Keep the same strict maxima while comparing only threshold candidates."""
    if data.dtype.kind != 'f' or data.dtype.itemsize not in (4, 8) or peaks.size < 65536:
        return None
    try:
        if np.count_nonzero(peaks) > min(peaks.size // 8, 65536):
            return None
        invalid = np.isnan(data)
        if np.count_nonzero(invalid) > 4096:
            return None
        words = data[invalid].view(np.dtype('u' + str(data.dtype.itemsize)).newbyteorder(data.dtype.byteorder))
        quiet = 1 << (51 if data.dtype.itemsize == 8 else 22)
        # Extra comparisons involving signalling NaNs can emit warnings even
        # when their center is below the threshold. Keep the original path.
        if np.any((words & quiet) == 0):
            return None
        ys, xs = np.nonzero(peaks)
        values = center[ys, xs]
        retained = np.ones(len(xs), dtype=bool)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dx or dy:
                    retained &= values > data[ys+3+dy, xs+3+dx]
        return ys[retained], xs[retained]
    except MemoryError:
        # Optional indexing never makes an otherwise usable frame fail.
        return None


def _single_pixel_warning(data: np.ndarray, finite: np.ndarray, *, sky=None) -> str | None:
    """Warn about isolated spikes only when no resolved source is detected.

    Ranking raw maxima by brightness preferentially selects hot pixels, not
    stars. First inspect every significant local maximum for a coherent
    multi-pixel profile. Detector spikes elsewhere do not make an otherwise
    visible star field unverified. If no such profile is present, require
    eight peaks and an 80% majority among the brightest twenty before warning.
    This is advisory morphology, not a diagnosis of hot pixels or validity.
    """
    data = np.asarray(data)
    if data.ndim != 2 or min(data.shape) < 7:
        return None
    if sky is None:
        background = float(np.median(finite))
        noise = float(1.4826 * np.median(np.abs(finite.astype(float) - background)))
    else:
        background, noise = sky
    noise = max(noise, np.finfo(float).eps * max(1., abs(background)) * 32)
    center = data[3:-3, 3:-3]
    peaks = np.isfinite(center) & (center > background + 8 * noise)
    sparse = _sparse_peak_indices(data, center, peaks)
    if sparse is None:
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dx or dy:
                    peaks &= center > data[3+dy:data.shape[0]-3+dy, 3+dx:data.shape[1]-3+dx]
        ys, xs = np.nonzero(peaks)
    else:
        ys, xs = sparse
    if len(xs) < 8:
        return None
    values = center[ys, xs]
    indices = np.argpartition(values, -20)[-20:] if len(xs) > 20 else np.arange(len(xs))
    measured = single_pixel = 0
    brightest = set(int(index) for index in indices)
    # Check sources outside the brightness shortlist too: real stars can be
    # fainter than detector defects that the supplied darks will subtract.
    for index in range(len(xs)):
        x, y = int(xs[index])+3, int(ys[index])+3
        patch = np.asarray(data[y-3:y+4, x-3:x+4], dtype=float)
        if not np.isfinite(patch).all():
            continue
        border = np.concatenate((patch[0], patch[-1], patch[1:-1, 0], patch[1:-1, -1]))
        local_background = float(np.median(border))
        excess = np.maximum(patch[2:5, 2:5] - local_background, 0)
        total = float(excess.sum())
        if total > 0:
            center_fraction = excess[1, 1] / total
            neighbors = excess.copy()
            neighbors[1, 1] = 0
            if center_fraction < 0.8 and np.count_nonzero(neighbors > 5 * noise) >= 2:
                return None
            if index in brightest:
                measured += 1
                single_pixel += bool(center_fraction >= 0.95)
    if measured >= 8 and single_pixel / measured >= 0.8:
        return (f"Single-pixel detections dominate ({single_pixel}/{measured} bright peaks); "
                "star field unverified. Possible hot pixels or undersampling.")
    return None


def image_statistics(data: np.ndarray, *, analysis=None) -> dict:
    analysis = analysis or ImageAnalysis(data)
    finite = analysis.finite
    if not finite.size:
        return {"minimum": None, "maximum": None, "constant": False, "maximum_percent": 0,
                "warning": "No finite image pixels.", "overexposed_percent": None}
    low, high = analysis.limits
    maximum_percent = float(np.count_nonzero(finite == high) / finite.size * 100)
    warning = None
    if low == high:
        warning = "All finite pixels have the same value; no star field is visible."
    elif maximum_percent >= 95:
        warning = f"{maximum_percent:.1f}% of finite pixels share the image's maximum value; check the star field."
    else:
        warning = _single_pixel_warning(data, finite, sky=analysis.sky)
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
            if hdu.header["NAXIS1"] * hdu.header["NAXIS2"] > 16_777_216:
                return "Automatic pixel check unavailable: image exceeds the 16-million-pixel preview limit."
            from .color_camera import identification_pixels
            return image_statistics(identification_pixels(hdu.data, hdu.header))["warning"]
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
