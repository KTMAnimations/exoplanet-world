"""independently verified soar soi detector registration"""
from contextvars import ContextVar
from functools import partial
from weakref import ref

import numpy as np

if __package__:
    from .noirlab_metadata import SOI_LAYOUTS
else:
    from noirlab_metadata import SOI_LAYOUTS


METHOD = "soi-detectors-v5"
SHAPE = (2028, 2048)
_CENTER = 1024 + 1014j
_cached_reference = None
_ordinary_soi = ContextVar("ordinary_soi", default=False)


def eligible(header):
    return (header.get("NLLAYOUT") in SOI_LAYOUTS and header.get("NLROLE") == "science"
            and header.get("TELESCOP") in ("SOAR 4.1m", "SOAR telescope")
            and str(header.get("INSTRUME", "")).strip().upper() == "SOI"
            and header.get("CCDSUM") == "2 2" and header.get("PIXSCALE") == .154)


def _same_setup(first, current):
    return (eligible(first) and eligible(current)
            and all(first.get(key) not in (None, "") and first[key] == current.get(key)
                    for key in ("NLLAYOUT", "NLHOST", "NLBAND", "EXPTIME")))


def row_burst(data, position):
    """check for a single illuminated readout row"""
    if getattr(data, "shape", None) != SHAPE:
        return False
    x, y = (round(float(value)) for value in position)
    if not (0 <= x < SHAPE[1] and 5 <= x % 512 < 507 and 0 < y < SHAPE[0]-1):
        return False
    #retain sky on both sides
    top = min(max(y-5, 0), SHAPE[0]-11)
    row = y - top
    stamp = np.asarray(data[top:top+11, x-5:x+6], dtype=float)
    if not np.isfinite(stamp).all():
        return False
    sky = np.concatenate((stamp[:row], stamp[row+1:]))
    background = np.median(sky)
    noise = max(.01, 1.4826 * np.median(abs(sky - background)))
    signal = np.maximum(stamp - background, 0.)
    return (signal[row].max() > 100 * noise and np.count_nonzero(signal[row] > 10 * noise) >= 3
            and signal[row].sum() > .95 * signal.sum())


def _row_controls(data, points):
    positions = np.asarray(points)
    if (positions.ndim != 2 or positions.shape[1] != 2 or len(positions) < 4
            or not np.isfinite(positions).all() or np.ptp(positions[:, 0]) < 24.):
        return False
    rows = positions[:, 1]
    if np.max(abs(rows - np.rint(rows[0]))) > .01:
        return False
    return sum(row_burst(data, point) for point in positions) >= max(3, len(positions) * .5)


def checked_alignment(match, source, current, first_header=None, header=None):
    """reject transforms supported only by readout artifacts"""
    active = _ordinary_soi.get() if first_header is None else _same_setup(first_header, header)
    if active and source.shape == current.shape == SHAPE and match[1] is not None:
        before, after = match[1]
        if _row_controls(source, before) and _row_controls(current, after):
            raise ValueError("Matching single-row readout artifacts cannot verify the stellar alignment.")
    return match


def _reference(data, extract):
    global _cached_reference
    if type(data) is not np.ndarray or data.flags.writeable or not data.flags.owndata:
        return extract(data)
    cached = _cached_reference
    if cached is None or cached[0]() is not data:
        cached = _cached_reference = ref(data), {}
    if extract not in cached[1]:
        cached[1][extract] = extract(data)
    return cached[1][extract]


def _xy(values):
    return np.column_stack((values.real, values.imag))


def _mosaic(points, gap, tilt):
    return points + (points.real >= 1024) * (gap + tilt * (points - _CENTER))


def _project(points, rotation, offset, gap, tilt):
    physical = rotation * _mosaic(points, gap, tilt) + offset
    right = (physical - gap + tilt * _CENTER) / (1 + tilt)
    return np.where(physical.real < 1024, physical, np.where(right.real >= 1024, right, np.nan + 1j*np.nan))


def _stars(data, *, level=False, binning=1, threshold=None):
    import sep

    if binning > 1:
        #average only for broad star detection
        rows, cols = (size // binning for size in SHAPE)
        pixels = np.asarray(data, dtype=np.float32, order="C").reshape(rows, binning, cols, binning).mean((1, 3))
    else:
        pixels = np.array(data, dtype=np.float64, order="C", copy=True)
    mask = ~np.isfinite(pixels)
    if mask.all():
        return np.empty(0, dtype=complex)
    if mask.any():
        pixels[mask] = np.median(pixels[~mask], overwrite_input=True)
    if level:
        #remove amplifier steps for detection only
        width = 512 // binning
        for start in range(0, pixels.shape[1], width):
            block = pixels[:, start:start + width]
            block -= np.median(block[::8, ::8])
    bg = sep.Background(pixels, mask=mask)
    pixels -= bg.back()
    noise = max(float(bg.globalrms), .01)
    area, min_width = (6, .7) if binning > 1 else (8 if level else 10, .8)
    threshold = threshold if threshold is not None else (2.5 if level else 3.)
    if np.count_nonzero(pixels > threshold * noise) >= sep.get_extract_pixstack():
        return np.empty(0, dtype=complex)
    try:
        objects = sep.extract(pixels, threshold, err=noise, mask=mask, minarea=area)
    except Exception as exc:
        if "pixel buffer full" not in str(exc).lower():
            raise
        return np.empty(0, dtype=complex)
    margin = 6 if binning > 1 else 5
    stars = objects[(objects["flag"] == 0) & (objects["x"] > margin) & (objects["x"] < pixels.shape[1] - 6)
                    & (objects["y"] > margin) & (objects["y"] < pixels.shape[0] - 6) & (objects["b"] > min_width)
                    & (objects["a"] < 2.5 * objects["b"])]
    stars = stars[np.argsort(stars["flux"])[::-1]][:50]
    if len(stars) < 10:
        return np.empty(0, dtype=complex)
    window = np.clip(np.sqrt(stars["a"] * stars["b"]), 1., 7. / binning) if binning > 1 else 2.5
    x, y, flags = sep.winpos(pixels, stars["x"], stars["y"], window, mask=mask)
    keep = (flags == 0) & (np.hypot(x - stars["x"], y - stars["y"]) * binning < 3)
    #convert back to original pixel centers
    center = (binning - 1) / 2
    return x[keep] * binning + center + 1j * (y[keep] * binning + center)


def _leveled(data):
    return _stars(data, level=True)


_binned_reference = partial(_stars, level=True, binning=2, threshold=3.)


def _centroid(data, position, *, smooth=False):
    import sep

    x, y = round(position.real), round(position.imag)
    #keep windows inside one amplifier
    if not (26 <= x % 512 < 486 and 26 <= y < 2002 and 0 <= x < 2048):
        return None
    patch = np.array(data[y-26:y+27, x-26:x+27], dtype=float, order="C", copy=True)
    if not np.isfinite(patch).all():
        return None
    patch -= np.median(patch)
    noise = max(1.4826 * np.median(np.abs(patch)), .01)
    if smooth:
        from scipy.ndimage import gaussian_filter
        #detect faint peaks in local windows
        filtered = gaussian_filter(patch, 2.)
        spread = 1.4826 * np.median(abs(filtered - np.median(filtered)))
        noise = max(.01, spread, noise / (4 * np.sqrt(np.pi)))
        objects = sep.extract(filtered, 5., err=noise, minarea=10, filter_kernel=None)
    else:
        objects = sep.extract(patch, 2.5, err=noise, minarea=5)
    nearby = objects[np.hypot(objects["x"] - 26, objects["y"] - 26) < 10.]
    if len(nearby) != 1:
        return None
    star = nearby[0]
    if star["flag"] or not .8 < star["b"] <= star["a"] < min(10., 2.5 * star["b"]):
        return None
    px, py, flags = sep.winpos(patch, nearby["x"], nearby["y"], 3. if smooth else 2.5)
    if flags[0] or np.hypot(px[0] - star["x"], py[0] - star["y"]) > 3.:
        return None
    point = complex(x + px[0] - 26, y + py[0] - 26)
    return point if abs(point - position) <= 10. else None


def _faint_peak(data, position):
    """find isolated dim peaks within one amplifier"""
    import sep
    from scipy.ndimage import gaussian_filter, maximum_filter

    x, y = round(position.real), round(position.imag)
    if not (0 <= x < 2048 and 8 <= x % 512 < 504 and 8 <= y < 2020):
        return None
    start = (x // 512) * 512
    left, right = max(start, x - 30), min(start + 512, x + 31)
    top, bottom = max(0, y - 30), min(2028, y + 31)
    patch = np.array(data[top:bottom, left:right], dtype=float, order="C", copy=True)
    if not np.isfinite(patch).all():
        return None
    patch -= np.median(patch)
    noise = max(.01, 1.4826 * np.median(abs(patch)))
    sigma = 2.75
    filtered = gaussian_filter(patch, sigma)
    spread = max(1.4826 * np.median(abs(filtered - np.median(filtered))), noise / (2 * np.sqrt(np.pi) * sigma))
    yy, xx = np.where((filtered == maximum_filter(filtered, size=5)) & (filtered > 5 * spread))
    nearby = np.hypot(xx + left - position.real, yy + top - position.imag) < 8.
    if nearby.sum() != 1:
        return None
    i, j = int(xx[nearby][0]), int(yy[nearby][0])
    if min(i, j, patch.shape[1] - i, patch.shape[0] - j) < 9:
        return None
    #reject isolated hot pixels and streaks
    core = patch[j-6:j+7, i-6:i+7]
    significant = core > 1.5 * noise
    if (np.max(core) > 8 * filtered[j, i] or np.count_nonzero(significant) < 12
            or min(significant.any(axis=0).sum(), significant.any(axis=1).sum()) < 4):
        return None
    px, py, flags = sep.winpos(patch, [i], [j], sigma)
    if flags[0] or np.hypot(px[0] - i, py[0] - j) > 2.5:
        return None
    point = complex(left + px[0], top + py[0])
    return point if abs(point - position) <= 10. else None


def _anchors(data, *, faint=False):
    points = []
    locate = _faint_peak if faint else _centroid
    for seed in _reference(data, _binned_reference if faint else _leveled):
        point = locate(data, seed)
        if point is not None and all(abs(point - other) >= 24. for other in points):
            points.append(point)
    return np.asarray(points, dtype=complex)


_faint_anchors = partial(_anchors, faint=True)


def _independent(source, current, target, measured):
    if len(source) < 9 or len(source) != len(current) or np.any((source.real >= 1024) != (current.real >= 1024)):
        return False
    for points, host in ((source, target), (current, measured)):
        if np.any(np.triu(np.abs(points[:, None] - points) < 24., 1)) or np.any(np.abs(points - host) < 24.):
            return False
    return True


def _distributed(points):
    right = points.real >= 1024
    return (min(right.sum(), (~right).sum()) >= 3 and min(np.ptp(points.real), np.ptp(points.imag)) >= 700
            and np.linalg.svd(_xy(points - points.mean()), compute_uv=False).min() >= 350)


def _rigid(source, current, target, measured):
    """fit small rotations without using the target"""
    if not _independent(source, current, target, measured):
        return None
    source, current = _mosaic(source, 52., 0.), _mosaic(current, 52., 0.)
    keep = np.ones(len(source), dtype=bool)
    for radius in (1.5, 1., 1.):
        before, after = source[keep], current[keep]
        dot = np.vdot(before - before.mean(), after - after.mean())
        if not abs(dot) > 0:
            return None
        rotation = dot / abs(dot)
        offset = after.mean() - rotation * before.mean()
        keep = np.abs(source * rotation + offset - current) <= radius
        if keep.sum() < 9 or keep.mean() < .75:
            return None
    if abs(rotation - 1) > .005:
        return None
    if not _distributed(before) or not _distributed(after):
        return None
    errors = np.abs(before * rotation + offset - after)
    target_error = abs(_project(target, rotation, offset, 52., 0.) - measured)
    if not (errors.max() <= 1. and np.mean(errors**2) <= .25 and target_error <= .5):
        return None

    def transform(positions):
        points = np.atleast_2d(positions)
        return _xy(_project(points[:, 0] + 1j * points[:, 1], rotation, offset, 52., 0.))

    return transform, {"method": METHOD, "matched_anchors": len(before),
                       "anchor_rms_pixels": float(np.sqrt(np.mean(errors**2))),
                       "target_residual_pixels": float(target_error), "rotation_degrees": float(np.angle(rotation, deg=True))}


def _small_affine(source, current, target, measured):
    """verify a small position-dependent drift"""
    if (len(source) < 12 or not _independent(source, current, target, measured)
            or (target.real >= 1024) != (measured.real >= 1024)):
        return None
    before, after = _mosaic(source, 52., 0.), _mosaic(current, 52., 0.)
    for stars, host in ((before, target), (after, measured)):
        if not _distributed(stars) or np.count_nonzero(abs(stars - _mosaic(host, 52., 0.)) < 650.) < 3:
            return None
    #fit displacement in physical detector coordinates
    design = np.column_stack((_xy((before - _CENTER) / 1024), np.ones(len(before))))
    motion = _xy(after - before)
    fit, _, rank, _ = np.linalg.lstsq(design, motion, rcond=None)
    if rank != 3 or np.linalg.norm(fit[:2] / 1024, ord=2) >= .0015:
        return None
    #exact leave one out residuals
    leverage = np.diag(design @ np.linalg.pinv(design))
    if np.any(leverage >= .8):
        return None
    errors = np.linalg.norm(motion - design @ fit, axis=1) / (1. - leverage)
    if not (errors.max() <= 1. and np.mean(errors**2) <= .25):
        return None

    def transform(positions):
        points = np.atleast_2d(positions)
        pixels = points[:, 0] + 1j * points[:, 1]
        physical = _mosaic(pixels, 52., 0.)
        offset = _xy((physical - _CENTER) / 1024) @ fit[:2] + fit[2]
        return _xy(_project(pixels, 1., offset[:, 0] + 1j * offset[:, 1], 52., 0.))

    error = abs(complex(*transform([target.real, target.imag])[0]) - measured)
    if not error <= .5:
        return None
    return transform, {"method": METHOD, "matched_anchors": len(before), "affine": True,
                       "anchor_rms_pixels": float(np.sqrt(np.mean(errors**2))), "target_residual_pixels": float(error)}


def _readout_row(data):
    """identify one mirrored burst across four amplifiers"""
    samples = data[:, ::8].reshape(SHAPE[0], 4, 64)
    bright = np.any(samples > 16000, axis=2)
    rows = np.flatnonzero(np.count_nonzero(bright, axis=1) >= 3)
    #distinguish absent and ambiguous bursts
    if not len(rows):
        return -1
    if len(rows) != 1 or not 0 < rows[0] < 2027:
        return None
    y = int(rows[0])
    stamp = np.array(data[y-1:y+2], dtype=float).reshape(3, 4, 512)
    if not np.isfinite(stamp).all():
        return None
    stamp[:, 1::2] = stamp[:, 1::2, ::-1]
    difference = stamp[1] - np.maximum(stamp[0], stamp[2])
    strong = difference > 5000
    columns = np.flatnonzero(strong.any(axis=0))
    if (len(columns) == 32 and np.ptp(columns) == 31 and np.min(strong.sum(axis=1)) >= 20
            and np.min(np.count_nonzero(difference > 30000, axis=1)) >= 7):
        return y
    return None


def _readout_offset(points, row):
    #opposite serial clocks after a burst
    phase = np.where(np.floor(points.real / 512) % 2, 1., -1.)
    return np.where((row > 0) & (points.imag > row), phase, 0.)


def _rigid_leave_one_out(source, current):
    #exclude each star from the fit
    x, y = _mosaic(source, 52., 0.), _mosaic(current, 52., 0.)
    u, v = x - x.mean(), y - y.mean()
    factor = len(u) / (len(u) - 1)
    dot = np.vdot(u, v) - factor * u.conj() * v
    if not np.isfinite(dot).all() or np.any(abs(dot) == 0):
        return None
    return abs(dot / abs(dot) * u - v) * factor


def _readout_shift(source, current, target, measured, first, last):
    """verify a discrete readout slip on independent stars"""
    if (len(source) < 12 or not _independent(source, current, target, measured)
            or np.any(source.real // 512 != current.real // 512)
            or abs(target.imag - first) < 12 or abs(measured.imag - last) < 12
            or np.any(abs(source.imag - first) < 12) or np.any(abs(current.imag - last) < 12)):
        return None
    source_offsets = _readout_offset(source, first)
    current_offsets = _readout_offset(current, last)
    before, after = source + source_offsets, current + current_offsets
    result = _rigid(before, after, target + _readout_offset(target, first),
                    measured + _readout_offset(measured, last))
    if result is None:
        return None
    fit, metrics = result
    keep = np.linalg.norm(fit(_xy(before)) - _xy(after), axis=1) <= 1.
    groups = np.unique((source_offsets - current_offsets)[keep], return_counts=True)[1]
    if np.count_nonzero(groups >= 3) < 2 or keep.sum() < max(12, .75 * len(source)):
        return None
    ordinary = _rigid_leave_one_out(source[keep], current[keep])
    corrected = _rigid_leave_one_out(before[keep], after[keep])
    if (ordinary is None or corrected is None or not corrected.max() <= 1.
            or not np.mean(corrected**2) <= min(.25, .8**2 * np.mean(ordinary**2))):
        return None

    def transform(positions):
        points = np.atleast_2d(positions)
        pixels = points[:, 0] + 1j * points[:, 1]
        mapped = fit(_xy(pixels + _readout_offset(pixels, first)))
        mapped[:, 0] -= _readout_offset(mapped[:, 0] + 1j * mapped[:, 1], last)
        return mapped

    rows = [y if y > 0 else None for y in (first, last)]
    return transform, {**metrics, "readout_rows": rows,
                       "held_out_rms_pixels": float(np.sqrt(np.mean(corrected**2)))}


def _short_shift(source, current, target, *, faint=False, affine=False, attempts=None):
    locate = _faint_peak if faint else _centroid
    host = locate(source, target)
    if host is None or abs(host - target) > 3.:
        return None
    measured = locate(current, host)
    if measured is None:
        return None
    anchors = _reference(source, _faint_anchors if faint else _anchors)
    anchors = anchors[np.abs(anchors - host) >= 24.]
    if faint:
        #brightest anchors survive shared dimming
        anchors = anchors[:18]
    pairs = [(seed, point) for seed in anchors if (point := locate(current, seed)) is not None]
    if len(pairs) < max(9, .5 * len(anchors)):
        return None
    before, after = np.asarray(pairs).T
    if attempts is not None:
        attempts.append((before, after, host, measured, faint))
    result = _rigid(before, after, host, measured)
    if result is None and affine:
        return _small_affine(before, after, host, measured)
    if faint and result is not None:
        result[1]["faint_detection"] = True
    return result


def _seed_offsets(source, current, turn):
    from scipy.spatial import cKDTree

    shifts = (_mosaic(current, 52., 0.)[:, None] - turn * _mosaic(source, 52., 0.)).ravel()
    tree = cKDTree(_xy(shifts))
    counts = tree.query_ball_point(tree.data, 9, return_length=True)
    return shifts, counts


def _quarter_turn(reference, current, target, turn, *, robust=False):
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
    shifts, counts = _seed_offsets(source, current, turn)
    if counts.max() < 9:
        return None
    offset = shifts[counts.argmax()]
    minimum = 9
    for radius in ((10, 3, 1.5, .85, .85) if robust else (10, 3, 1.5)):
        predicted = rotation * _mosaic(source, gap, tilt) + offset
        distance, nearest = cKDTree(_xy(_mosaic(current, gap, tilt))).query(_xy(predicted))
        good = distance < radius
        indices = nearest[good]
        if len(indices) < minimum or len(set(indices)) != len(indices):
            return None
        if radius == 1.5:
            minimum = max(minimum, .75 * len(indices))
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
    if robust:
        for points, host in ((start, check), (end, current[hits[0]])):
            if (np.any(np.triu(abs(points[:, None] - points) < 24., 1))
                    or np.any(abs(points - host) < 24.)
                    or np.linalg.svd(_xy(points - points.mean()), compute_uv=False).min() < 350):
                return None

    def transform(positions):
        points = np.atleast_2d(positions)
        return _xy(_project(points[:, 0] + 1j * points[:, 1], *fit))

    transform._soi_metrics = {"method": METHOD, "matched_anchors": len(start),
                              "anchor_rms_pixels": float(np.sqrt(np.mean(errors**2))),
                              "target_residual_pixels": float(abs(current[hits[0]] - expected)),
                              "rotation_degrees": float(np.angle(rotation, deg=True))}
    return transform


def _windowed_turn(reference, candidates, data, target, turn):
    """use rough offsets for detection only"""
    hosts = reference[abs(reference - target) < 4.]
    anchors = reference[abs(reference - target) >= 24.]
    if len(hosts) != 1 or len(anchors) < 9 or len(candidates) < 10:
        return None
    shifts, counts = _seed_offsets(anchors, candidates, turn)
    if counts.max() < 6:
        return None
    neighborhood = abs(shifts - shifts[counts.argmax()]) < 9.
    rough = shifts[neighborhood].mean()
    predicted = _project(np.r_[anchors, hosts], turn, rough, 52., 0.)
    detected = [point for seed in predicted if np.isfinite(seed)
                and (point := _centroid(data, seed, smooth=True)) is not None]
    #repeat full fit from measured stars
    return _quarter_turn(reference, np.asarray(detected, dtype=complex), target, turn, robust=True)


def _broad_turn(source, current, target):
    """detect broad pairs at independent resolutions"""
    solutions = []
    catalogs = [_reference(source, _binned_reference), _reference(source, _leveled)]
    for size, threshold in ((4, 3.), (2, 4.), (2, 2.5)):
        after = _stars(current, level=True, binning=size, threshold=threshold)
        for before in catalogs:
            for turn in (1j, -1j):
                transform = _quarter_turn(before, after, target, turn, robust=True)
                if transform is not None:
                    transform._soi_metrics["detection_binning"] = size
                    solutions.append(transform)
    if not solutions:
        for turn in (1j, -1j):
            transform = _windowed_turn(catalogs[0], after, current, target, turn)
            if transform is not None:
                transform._soi_metrics["windowed_detection"] = True
                solutions.append(transform)
    if not solutions:
        return None
    #independent scales must agree
    projected = np.asarray([f([target.real, target.imag])[0] for f in solutions])
    if (np.max(np.linalg.norm(projected[:, None] - projected, axis=-1)) > 1.
            or np.ptp([f._soi_metrics["rotation_degrees"] for f in solutions]) > .1):
        return None
    best = min(solutions, key=lambda f: (-f._soi_metrics["matched_anchors"], f._soi_metrics["anchor_rms_pixels"]))
    return best, best._soi_metrics


def mosaic_registration(source, current, first_header, header, target, comparisons, *, legacy=False):
    if (source.shape != SHAPE or current.shape != SHAPE or header.get("NLLAYOUT") not in SOI_LAYOUTS
            or first_header.get("NLLAYOUT") != header["NLLAYOUT"]):
        return None
    try:
        verified = _same_setup(first_header, header)
        if not verified and not legacy:
            return None
        position = complex(*target)
        try:
            #mechanical rotator also tracks the sky
            angle = (float(header["ROTATOR"]) - float(first_header["ROTATOR"]) + 180) % 360 - 180
        except (KeyError, TypeError, ValueError, OverflowError):
            angle = np.nan
        nearby = verified and abs(angle) <= 60
        attempts = [] if nearby and header["NLLAYOUT"] == "soi-568" else None
        match = _short_shift(source, current, position, affine=nearby, attempts=attempts) if verified else None
        if match is None and nearby:
            match = _short_shift(source, current, position, faint=True, attempts=attempts)
        if match is None and attempts:
            first = _reference(source, _readout_row)
            last = _readout_row(current)
            if first is not None and last is not None and first != last:
                for before, after, host, measured, faint in attempts:
                    match = _readout_shift(before, after, host, measured, first, last)
                    if match is not None:
                        if faint:
                            match[1]["faint_detection"] = True
                        break
        if match is None and abs(angle) > 60:
            for extract in ((_stars, _leveled) if verified else (_stars,)):
                before, after = _reference(source, extract), extract(current)
                solutions = [found for turn in (1j, -1j)
                             if (found := _quarter_turn(before, after, position, turn)) is not None]
                if len(solutions) > 1:
                    return None
                if solutions:
                    match = solutions[0], solutions[0]._soi_metrics
                    break
            if verified and match is None:
                match = _broad_turn(source, current, position)
        if match is None:
            return None
        solved, metrics = match
        mapped = solved([target, *comparisons])
        visible = np.all((mapped >= 0) & (mapped < [2048, 2028]), axis=1)
        if visible[0] and (len(visible) == 1 or visible[1:].any()):
            #keep original comparison indices across frames
            solved._soi_unavailable = frozenset(np.flatnonzero(~visible[1:]))
            return solved, metrics
    except (ValueError, TypeError, KeyError, RuntimeError, OverflowError, np.linalg.LinAlgError, FloatingPointError, MemoryError):
        pass
    return None


def register(ordinary, images, filename, first_header, header, x, y, comparisons):
    """use verified transforms before ordinary registration"""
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
    if images.shape == (2, *SHAPE):
        recovered = mosaic_registration(images[1], images[0], first_header, header, [x, y], comparisons, legacy=True)
        if recovered is not None:
            return recovered[0]
        if _same_setup(first_header, header):
            #allow ordinary median retry on artifacts
            token = _ordinary_soi.set(True)
            try:
                return ordinary(images, filename)
            finally:
                _ordinary_soi.reset(token)
    return ordinary(images, filename)
