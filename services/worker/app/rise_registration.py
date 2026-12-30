"""verify compact sources in sparse liverpool rise images"""
from weakref import ref

import numpy as np

try:
    from .liverpool_metadata import is_rise, validate_header
except ImportError:
    from liverpool_metadata import is_rise, validate_header


METHOD = "rise-compact-translation"
_cached_reference = None


def _stars(data):
    """reject hot pixels and diffuse flat residuals"""
    import sep

    pixels = np.array(data, dtype=np.float64, order="C", copy=True)
    if not np.isfinite(pixels).all():
        raise ValueError("Missing RISE pixels")
    background = sep.Background(pixels)
    pixels -= background.back()
    stars = sep.extract(pixels, 5., err=max(float(background.globalrms), .01), minarea=5)
    stars = stars[(stars["flag"] == 0) & (stars["b"] > .8) & (stars["a"] < 6)
                  & (stars["a"] < 2 * stars["b"]) & (stars["x"] > 5) & (stars["x"] < 507)
                  & (stars["y"] > 5) & (stars["y"] < 507)]
    if len(stars) > 50:
        raise ValueError("Crowded RISE field")
    return np.column_stack((stars["x"], stars["y"]))


def field_warning(data, header):
    """require failed seeing, astrometry and stellar profiles"""
    if (data.shape != (513, 513) or not is_rise(header)
            or not all(header.get(key) == 999 for key in ("L1SEEING", "L1SEESEC", "SEEING"))
            or header.get("WCS_ERR") not in (2, 3) or header.get("WCSMATCH") != 0):
        return None
    try:
        from .comparison_stars import measure_star
        validate_header(header)
        count = 0
        for x, y in _stars(data):
            try:
                measure_star(data, x, y)
            except ValueError:
                continue
            count += 1
            if count >= 2:
                return None
    except (ImportError, ValueError, TypeError, KeyError, RuntimeError, FloatingPointError, MemoryError):
        return None
    return ("Liverpool RISE could not measure seeing or solve this frame. "
            "Fewer than two stars passed the image checks.")


def _reference_stars(source):
    global _cached_reference
    #only reuse immutable registration copies
    if type(source) is not np.ndarray or source.flags.writeable or not source.flags.owndata:
        return _stars(source)
    cached = _cached_reference
    if cached and cached[0]() is source:
        return cached[1]
    points = _stars(source)
    _cached_reference = ref(source), points
    return points


def _translation(source, destination, target, comparisons):
    """fit three independent stars and test the target"""
    if min(len(source), len(destination)) < 4:
        return None
    candidates = np.flatnonzero(np.linalg.norm(source - target, axis=1) < 3)
    if len(candidates) != 1:
        return None
    pairs = np.linalg.norm(source[:, None] - destination, axis=2) < 12
    if pairs.sum(axis=0).max() > 1 or pairs.sum(axis=1).max() > 1:
        return None
    left, right = np.nonzero(pairs)
    held = left == candidates[0]
    if len(left) < 4 or not held.any():
        return None
    anchors = source[left[~held]]
    if (np.ptp(anchors, axis=0).min() < 50
            or np.linalg.svd(anchors - anchors.mean(axis=0), compute_uv=False).min() < 10):
        return None
    if not any(np.count_nonzero(np.linalg.norm(anchors - pixel, axis=1) < 3) == 1 for pixel in comparisons):
        return None
    displacements = destination[right] - source[left]
    offset = displacements[~held].mean(axis=0)
    errors = np.linalg.norm(displacements - offset, axis=1)
    rms = float(np.sqrt(np.mean(errors[~held] ** 2)))
    if not (errors.max() <= .5 and rms <= .35):
        return None

    def transform(positions):
        return np.atleast_2d(positions) + offset

    return transform, {"method": METHOD, "matched_anchors": len(anchors), "translation_pixels": offset.tolist(),
                       "anchor_rms_pixels": rms, "target_residual_pixels": float(errors[held][0])}


def registration(source, destination, first, current, target, comparisons):
    """accept only verified tracking within one run"""
    if (source.shape != (513, 513) or destination.shape != source.shape
            or not is_rise(first) or not is_rise(current)):
        return None
    try:
        for key in ("PROPID", "GROUPID", "RUNNUM", "OBSID", "FILTER1", "EXPTIME", "PIXSCALE", "WROTSKY"):
            if first[key] in (None, "") or first[key] != current[key]:
                return None
        validate_header(first)
        validate_header(current)
        return _translation(_reference_stars(source), _stars(destination), target, comparisons)
    except (ImportError, ValueError, TypeError, KeyError, RuntimeError, FloatingPointError, MemoryError, np.linalg.LinAlgError):
        return None
