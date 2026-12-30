"""registration across quarter turns of soar soi"""
import numpy as np


_CENTER = 1024 + 1014j


def _xy(values):
    return np.column_stack((values.real, values.imag))


def _mosaic(points, gap, tilt):
    return points + (points.real >= 1024) * (gap + tilt * (points - _CENTER))


def _project(points, rotation, offset, gap, tilt):
    physical = rotation * _mosaic(points, gap, tilt) + offset
    right = (physical - gap + tilt * _CENTER) / (1 + tilt)
    return np.where(physical.real < 1024, physical, np.where(right.real >= 1024, right, np.nan + 1j*np.nan))


def _stars(data):
    import sep

    pixels = np.array(data, dtype=np.float64, order="C", copy=True)
    mask = ~np.isfinite(pixels)
    if mask.all():
        return np.empty(0, dtype=complex)
    if mask.any():
        pixels[mask] = np.median(pixels[~mask], overwrite_input=True)
    bg = sep.Background(pixels, mask=mask)
    pixels -= bg.back()
    objects = sep.extract(pixels, 3., err=max(float(bg.globalrms), .01), mask=mask, minarea=10)
    stars = objects[(objects["flag"] == 0) & (objects["x"] > 5) & (objects["x"] < 2042)
                    & (objects["y"] > 5) & (objects["y"] < 2022) & (objects["b"] > .8)
                    & (objects["a"] < 2.5 * objects["b"])]
    stars = stars[np.argsort(stars["flux"])[::-1]][:50]
    if len(stars) < 10:
        return np.empty(0, dtype=complex)
    x, y, flags = sep.winpos(pixels, stars["x"], stars["y"], 2.5, mask=mask)
    keep = (flags == 0) & (np.hypot(x - stars["x"], y - stars["y"]) < 3)
    return x[keep] + 1j * y[keep]


def _quarter_turn(reference, current, target, turn):
    from scipy.spatial import cKDTree

    if min(len(reference), len(current)) < 10:
        return None
    candidates = np.flatnonzero(np.abs(reference - target) < 4)
    if len(candidates) != 1:
        return None
    check = reference[candidates[0]]
    source = np.delete(reference, candidates[0])
    #seed shifts across both detectors
    gap, tilt, rotation = 52., 0., turn
    shifts = (_mosaic(current, gap, tilt)[:, None] - turn * _mosaic(source, gap, tilt)).ravel()
    tree = cKDTree(_xy(shifts))
    counts = tree.query_ball_point(tree.data, 9, return_length=True)
    if counts.max() < 9:
        return None
    offset = shifts[counts.argmax()]
    for radius in (10, 3, 1.5):
        predicted = rotation * _mosaic(source, gap, tilt) + offset
        distance, nearest = cKDTree(_xy(_mosaic(current, gap, tilt))).query(_xy(predicted))
        good = distance < radius
        indices = nearest[good]
        if len(indices) < 9 or len(set(indices)) != len(indices):
            return None
        start, end = source[good], current[indices]
        before, after = start.real >= 1024, end.real >= 1024
        if (min(before.sum(), (~before).sum(), after.sum(), (~after).sum()) < 3
                or min(np.ptp(start.imag), np.ptp(start.real), np.ptp(end.imag), np.ptp(end.real)) < 700):
            return None
        #fit shared gap and detector tilt
        for _ in range(4):
            design = np.column_stack((start, np.ones(len(start)), rotation * before - after,
                                      rotation * before * (start - _CENTER) - after * (end - _CENTER)))
            fit, _, rank, _ = np.linalg.lstsq(design, end, rcond=None)
            if rank != 4:
                return None
            rotation, offset, gap, tilt = fit
    if not (abs(rotation - turn) < .005 and 40 < gap.real < 65 and abs(gap.imag) < 10 and abs(tilt) < .005):
        return None
    errors = abs(_project(start, *fit) - end)
    if not (errors.max() <= 1 and np.mean(errors ** 2) <= .25):
        return None
    #independently verify the held out target
    expected = _project(check, *fit)
    hits = np.flatnonzero(np.abs(current - expected) < .5)
    if len(hits) != 1 or hits[0] in indices:
        return None

    def transform(positions):
        points = np.atleast_2d(positions)
        return _xy(_project(points[:, 0] + 1j * points[:, 1], *fit))

    return transform


def register(ordinary, images, filename, first_header, header, x, y, comparisons):
    """use verified quarter turns for rotated mosaics"""
    if images.shape == (2, 2056, 2048) and first_header.get("INSTRUME") == "IO:O":
        try:
            from .ioo_registration import registration
        except ImportError:
            from ioo_registration import registration
        recovered = registration(images[1], images[0], first_header, header, [x, y])
        if recovered is not None:
            return recovered[0]
    if images.shape == (2, 513, 513) and first_header.get("EWRISERG"):
        try:
            from .rise_registration import METHOD, registration
        except ImportError:
            from rise_registration import METHOD, registration
        if first_header["EWRISERG"] == METHOD:
            recovered = registration(images[1], images[0], first_header, header, [x, y], comparisons)
            if recovered is not None:
                return recovered[0]
    if (images.shape == (2, 2028, 2048) and header.get("NLLAYOUT") in ("soi-563", "soi-568")
            and first_header.get("NLLAYOUT") == header["NLLAYOUT"]):
        try:
            angle = (float(header["ROTATOR"]) - float(first_header["ROTATOR"]) + 180) % 360 - 180
            if abs(angle) > 60:
                #mechanical rotator also tracks the sky
                source, current = _stars(images[1]), _stars(images[0])
                solutions = [match for turn in (1j, -1j)
                             if (match := _quarter_turn(source, current, complex(x, y), turn)) is not None]
                if len(solutions) == 1:
                    solved = solutions[0]
                    mapped = solved([[x, y], *comparisons])
                    visible = np.all((mapped >= 0) & (mapped < [2048, 2028]), axis=1)
                    if visible[0] and (len(visible) == 1 or visible[1:].any()):
                        #keep original comparison indices across frames
                        solved._soi_unavailable = frozenset(np.flatnonzero(~visible[1:]))
                        return solved
        except (ValueError, TypeError, KeyError, RuntimeError, np.linalg.LinAlgError, FloatingPointError, MemoryError):
            pass
    return ordinary(images, filename)
