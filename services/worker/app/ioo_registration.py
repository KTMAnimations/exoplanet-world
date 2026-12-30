"""verify short rigid shifts on a trailed io:o reference"""
from weakref import ref

import numpy as np

try:
    from .liverpool_metadata import validate_header
except ImportError:
    from liverpool_metadata import validate_header


METHOD = "ioo-rigid-stars-v1"
SHAPE = (2056, 2048)
_cached_reference = None


def _camera(header):
    return (header.get("TELESCOP") == "Liverpool Telescope" and header.get("INSTRUME") == "IO:O"
            and header.get("CCDXBIN") == header.get("CCDYBIN") == 2 and header.get("WCS_ERR") == 0
            and 10 <= header.get("WCSMATCH", 0) <= header.get("WCSNREF", 0))


def eligible(header):
    try:
        return _camera(header) and all(header.get(key) == 999 for key in ("SEEING", "L1SEEING", "L1SEESEC"))
    except (ValueError, TypeError):
        return False


def _same_run(first, current):
    if not eligible(first) or not _camera(current) or not 0 < current.get("L1SEEING", 0) < 999:
        return False
    for key in ("PROPID", "GROUPID", "RUNNUM", "OBSID", "FILTER1", "FILTER2", "EXPTIME", "PIXSCALE"):
        if first[key] in (None, "") or first[key] != current[key]:
            return False
    validate_header(first)
    validate_header(current)
    return (abs(first["WROTSKY"] - current["WROTSKY"]) <= .001
            and abs(first["ROTSKYPA"] - current["ROTSKYPA"]) <= .05)


def _centroid(data, position):
    import sep

    x, y = np.rint(position).astype(int)
    if not (28 <= x < data.shape[1] - 28 and 28 <= y < data.shape[0] - 28):
        return None
    patch = np.array(data[y-28:y+29, x-28:x+29], dtype=float, order="C", copy=True)
    if not np.isfinite(patch).all():
        return None
    patch -= np.median(patch)
    noise = max(.01, 1.4826 * np.median(np.abs(patch)))
    stars = sep.extract(patch, 5., err=noise, minarea=5)
    nearby = stars[np.hypot(stars["x"] - 28, stars["y"] - 28) <= 12.]
    if len(nearby) != 1:
        return None
    star = nearby[0]
    if star["flag"] or not (1. < star["b"] <= star["a"] < min(10., 2.5 * star["b"])):
        return None
    px, py, flags = sep.winpos(patch, nearby["x"], nearby["y"], 4.)
    if flags[0] or np.hypot(px[0] - star["x"], py[0] - star["y"]) > 4.:
        return None
    point = np.array([x + px[0] - 28, y + py[0] - 28])
    return point if np.linalg.norm(point - position) <= 12. else None


def _anchors(data):
    import sep

    pixels = np.array(data, dtype=float, order="C", copy=True)
    if not np.isfinite(pixels).all():
        return np.empty((0, 2))
    background = sep.Background(pixels)
    pixels -= background.back()
    stars = sep.extract(pixels, 5., err=max(.01, float(background.globalrms)), minarea=5)
    stars = stars[(stars["flag"] == 0) & (stars["b"] > 1.) & (stars["a"] < 2.5 * stars["b"])]
    #allow full cutouts after displacement
    stars = stars[(stars["x"] >= 40) & (stars["x"] < data.shape[1] - 40)
                  & (stars["y"] >= 40) & (stars["y"] < data.shape[0] - 40)]
    if not 10 <= len(stars) <= 60:
        return np.empty((0, 2))
    points = [(star["x"], star["y"]) for star in stars]
    return np.asarray([point for seed in points if (point := _centroid(data, seed)) is not None]).reshape(-1, 2)


def _reference(data):
    global _cached_reference
    if type(data) is not np.ndarray or data.flags.writeable or not data.flags.owndata:
        return _anchors(data)
    cached = _cached_reference
    if cached and cached[0]() is data:
        return cached[1]
    points = _anchors(data)
    _cached_reference = ref(data), points
    return points


def _rigid(source, current, target, measured):
    """fit independent anchors and withhold the target"""
    if len(source) < 10 or len(source) != len(current):
        return None
    for points, host in ((source, target), (current, measured)):
        distances = np.linalg.norm(points[:, None] - points, axis=2)
        if np.any(np.triu(distances <= 24., 1)) or np.any(np.linalg.norm(points - host, axis=1) <= 24.):
            return None
    shifts = current - source
    use = np.linalg.norm(shifts - np.median(shifts, axis=0), axis=1) <= 1.
    if use.sum() < 10 or use.mean() < .75:
        return None
    before, after = source[use], current[use]
    center, destination = before.mean(axis=0), after.mean(axis=0)
    if (np.ptp(before, axis=0).min() < 1024
            or np.linalg.svd(before - center, compute_uv=False).min() < 512):
        return None
    left, right = before - center, after - destination
    dot = np.vdot(left[:, 0] + 1j * left[:, 1], right[:, 0] + 1j * right[:, 1])
    if not (abs(dot) > 0 and abs(np.angle(dot, deg=True)) <= .03):
        return None
    rotation = dot / abs(dot)
    matrix = np.array([[rotation.real, rotation.imag], [-rotation.imag, rotation.real]])

    def transform(positions):
        return (np.atleast_2d(positions) - center) @ matrix + destination

    residuals = np.linalg.norm(transform(before) - after, axis=1)
    rms = float(np.sqrt(np.mean(residuals ** 2)))
    target_error = float(np.linalg.norm(transform(target)[0] - measured))
    if not (rms <= .5 and residuals.max() <= 1. and target_error <= .5):
        return None
    return transform, {"method": METHOD, "matched_anchors": len(before), "anchor_rms_pixels": rms,
                       "target_residual_pixels": target_error, "rotation_degrees": float(np.angle(rotation, deg=True))}


def registration(source, destination, first, current, target):
    if source.shape != SHAPE or destination.shape != SHAPE:
        return None
    try:
        if not _same_run(first, current):
            return None
        host = _centroid(source, target)
        if host is None or np.linalg.norm(host - target) > 3.:
            return None
        measured = _centroid(destination, host)
        if measured is None:
            return None
        anchors = _reference(source)
        anchors = anchors[np.linalg.norm(anchors - host, axis=1) > 24.]
        pairs = [(anchor, point) for anchor in anchors if (point := _centroid(destination, anchor)) is not None]
        if len(pairs) < max(10, .75 * len(anchors)):
            return None
        before, after = np.asarray(pairs).transpose(1, 0, 2)
        return _rigid(before, after, host, measured)
    except (ImportError, ValueError, TypeError, KeyError, RuntimeError, FloatingPointError, MemoryError, np.linalg.LinAlgError):
        return None
