"""advisory frame flags, never exclude files"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from astropy.io import fits

from .image_analysis import ImageAnalysis, image_too_large


FRAME_CHECKS_VERSION = 3


def _sparse_peak_indices(data, center, peaks):
    """same maxima, compare threshold candidates only"""
    if peaks.size < 65536 or (data.dtype != np.uint16 and (data.dtype.kind != 'f' or data.dtype.itemsize not in (4, 8))):
        return None
    try:
        if np.count_nonzero(peaks) > min(peaks.size // 8, 65536):
            return None
        if data.dtype.kind == 'f':
            invalid = np.isnan(data)
            if np.count_nonzero(invalid) > 4096:
                return None
            words = data[invalid].view(np.dtype('u' + str(data.dtype.itemsize)).newbyteorder(data.dtype.byteorder))
            quiet = 1 << (51 if data.dtype.itemsize == 8 else 22)
            #keep original path for signalling nans
            if np.any((words & quiet) == 0):
                return None
        #scan contiguous mask in row order
        ys, xs = np.divmod(np.flatnonzero(peaks), peaks.shape[1])
        return _strict_maxima(data, center, ys, xs)
    except MemoryError:
        #optional indexing never fails a frame
        return None


def _strict_maxima(data, center, ys, xs):
    values = center[ys, xs]
    retained = np.ones(len(xs), dtype=bool)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                retained &= values > data[ys+3+dy, xs+3+dx]
    return ys[retained], xs[retained]


def _peak_indices(data, center, threshold):
    from .frame_statistics import bright_indices
    candidates = bright_indices(data, threshold)
    if candidates is not None:
        try:
            return _strict_maxima(data, center, *candidates)
        except MemoryError:
            del candidates
    peaks = center > threshold if data.dtype == np.uint16 else np.isfinite(center) & (center > threshold)
    sparse = _sparse_peak_indices(data, center, peaks)
    if sparse is not None:
        return sparse
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                peaks &= center > data[3+dy:data.shape[0]-3+dy, 3+dx:data.shape[1]-3+dx]
    return np.nonzero(peaks)


def _single_pixel_warning(data: np.ndarray, *, sky) -> str | None:
    """warn about spikes when no source found"""
    data = np.asarray(data)
    if data.ndim != 2 or min(data.shape) < 7:
        return None
    background, noise = sky
    noise = max(noise, np.finfo(float).eps * max(1., abs(background)) * 32)
    center = data[3:-3, 3:-3]
    threshold = background + 8 * noise
    ys, xs = _peak_indices(data, center, threshold)
    if len(xs) < 8:
        return None
    values = center[ys, xs]
    indices = np.argpartition(values, -20)[-20:] if len(xs) > 20 else np.arange(len(xs))
    measured = single_pixel = 0
    brightest = set(int(index) for index in indices)
    #check sources beyond brightness shortlist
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
    count, peaks = analysis.counts
    if not count:
        return {"minimum": None, "maximum": None, "constant": False, "maximum_percent": 0,
                "warning": "No finite image pixels.", "overexposed_percent": None}
    low, high = analysis.limits
    maximum_percent = float(peaks / count * 100)
    warning = None
    if low == high:
        warning = "All finite pixels have the same value; no star field is visible."
    elif maximum_percent >= 95:
        warning = f"{maximum_percent:.1f}% of finite pixels share the image's maximum value; check the star field."
    else:
        warning = _single_pixel_warning(data, sky=analysis.sky)
    #observed peak is not saturation limit
    return {"minimum": low, "maximum": high, "constant": low == high,
            "maximum_percent": maximum_percent, "warning": warning, "overexposed_percent": None}


def image_warning(hdu) -> str | None:
    try:
        if image_too_large(hdu.header["NAXIS1"], hdu.header["NAXIS2"], header=hdu.header):
            return "Automatic pixel check unavailable: image exceeds the 16-million-pixel preview limit."
        from .color_camera import identification_pixels
        return image_statistics(identification_pixels(hdu.data, hdu.header))["warning"]
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        return "Automatic pixel check could not read this FITS image."


def frame_warning(file: Path) -> str | None:
    try:
        with fits.open(file, memmap=False) as hdus:
            hdu = next((item for item in hdus if item.header.get("NAXIS") == 2), None)
            if hdu is None:
                return "Image is not two-dimensional."
            return image_warning(hdu)
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        return "Automatic pixel check could not read this FITS image."


def add_cached_frame_warnings(dataset: Path, review: dict, revision: str) -> dict:
    """enrich old reviews, keep identity and inputs"""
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
