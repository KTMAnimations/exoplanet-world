"""Verify relative motion using BANZAI pixel detections."""
from pathlib import Path

import numpy as np
from astropy.io import fits

from .lco_pixels import banzai_structure


class CatalogMotion(dict):
    """Keep measured ring centers with verified shifts."""

    def __init__(self):
        super().__init__()
        self.rings = {}
        self.alternate = None

    def add(self, name, shift, ring):
        self[name] = tuple(map(float, shift))
        if ring is not None:
            center, profile = ring
            self.rings[name] = (*map(float, center), int(profile.argmax()))


def _sources(hdus, shape):
    cat = hdus["CAT"]
    if (not isinstance(cat, fits.BinTableHDU) or not 7 <= cat.header["NAXIS2"] <= 100000
            or cat.header["NAXIS1"] * cat.header["NAXIS2"] > 32 * 1024**2):
        return None
    rows = cat.data
    #banzai uses one-based pixel coordinates
    xy = np.column_stack((rows["xwin"], rows["ywin"])).astype(float) - 1
    flux, err = rows["flux"], rows["fluxerr"]
    good = ((rows["flag"] == 0) & (err > 0) & (flux > 12 * err) & np.isfinite(flux)
            & (rows["b"] > .7) & (rows["a"] < 2 * rows["b"])
            & (xy > 10).all(axis=1) & (xy < np.array(shape) - 11).all(axis=1))
    return xy[good][np.argsort(-flux[good])]


def _target(hdus, points, predicted, radius):
    distances = np.linalg.norm(points - predicted, axis=1)
    if (distances <= radius).sum() != 1 or (distances <= 6).sum() != 1:
        return None
    center = points[distances.argmin()]
    x, y = np.rint(center).astype(int)
    patch = hdus["SCI"].section[y-4:y+5, x-4:x+5]
    if (patch.shape != (9, 9) or not np.isfinite(patch).all()
            or hdus["BPM"].section[y-2:y+3, x-2:x+3].any()):
        return None
    #check measured peak against actual pixels
    sky = np.median(patch)
    if np.max(patch[2:7, 2:7]) <= sky + 3 * np.median(np.abs(patch - sky)):
        return center if _broad_target(hdus, center) else None
    return center


def _broad_target(hdus, center, *, locate_only=False):
    #wide stars fill the central patch
    image = hdus["SCI"]
    x, y = np.rint(center).astype(int)
    if min(x, y, image.shape[1]-1-x, image.shape[0]-1-y) < 24:
        return False
    cat = hdus["CAT"].data
    distances = np.hypot(cat["xwin"] - 1 - center[0], cat["ywin"] - 1 - center[1])
    if not np.isfinite(distances).all() or (distances < 24).sum() != 1:
        return False
    box = np.s_[y-24:y+25, x-24:x+25]
    pixels, mask = image.section[box].astype(float), hdus["BPM"].section[box]
    if pixels.shape != (49, 49) or mask.shape != pixels.shape:
        return False
    v, u = np.mgrid[-24:25, -24:25]
    u, v = u + x - center[0], v + y - center[1]
    distance = np.hypot(u, v)
    core = distance < 10
    limits = [float(image.header.get(key, 0)) for key in ("SATURATE", "MAXLIN")]
    if (mask[distance < (14 if locate_only else 10)].any() or not np.isfinite(pixels).all() or not np.isfinite(limits).all()
            or min(limits) <= 0 or pixels[core].max() >= min(limits)):
        return False
    sky = pixels[(distance >= 16) & (distance < 24) & (mask == 0)]
    if sky.size < 800:
        return False
    level = np.median(sky)
    noise = max(1., 1.4826 * np.median(np.abs(sky - level)))
    signal = pixels - level
    peak = np.median(signal[distance < 2.5])
    #outer wings only guide another solve
    wings = (distance >= 12) & (distance < 14) if locate_only else core & (distance >= 8)
    if (peak < max(15 * noise, .7 * signal[core].max())
            or np.median(signal[distance < 1.5]) < .85 * peak
            or np.median(signal[wings]) > .2 * peak):
        return False
    #confirm a single extended peak
    weights = np.maximum(signal - 4 * noise, 0.) * core
    weights /= weights.sum()
    dx, dy = (weights * u).sum(), (weights * v).sum()
    if np.hypot(dx, dy) > .5:
        return False
    offsets = np.array([u - dx, v - dy]).reshape(2, -1)
    small, large = np.linalg.eigvalsh((offsets * weights.ravel()) @ offsets.T)
    return bool(small >= 1.5**2 and large <= min(5**2, 4 * small))


def _reference_detection(hdus, points, predicted):
    #only locate a replacement reference
    cat = hdus["CAT"].data
    xy = np.column_stack((cat["xwin"], cat["ywin"])).astype(float) - 1
    distance = np.linalg.norm(xy - predicted, axis=1)
    if not np.isfinite(distance).all() or (distance <= 6).sum() != 1:
        return None
    i = distance.argmin()
    if distance[i] > 4:
        return None
    if cat["flag"][i] == 0 and (not (points == xy[i]).all(axis=1).any()
                                or not _broad_target(hdus, xy[i], locate_only=True)):
        return None
    return xy[i]


def _annular_target(hdus, predicted, tolerance):
    """Measure a single defocused star split by the source extractor."""
    image = hdus["SCI"]
    x, y = np.rint(predicted).astype(int)
    if min(x, y, image.shape[1]-1-x, image.shape[0]-1-y) < 28:
        return None
    box = np.s_[y-28:y+29, x-28:x+29]
    pixels = image.section[box].astype(float)
    limits = [float(image.header[key]) for key in ("SATURATE", "MAXLIN")]
    if (pixels.shape != (57, 57) or not np.isfinite(pixels).all()
            or not np.isfinite(limits).all() or min(limits) <= 0 or pixels.max() >= min(limits)):
        return None
    v, u = np.mgrid[-28:29, -28:29]
    r = np.hypot(u, v)
    sky = pixels[r >= 22]
    level = np.median(sky)
    noise = max(1., 1.4826 * np.median(np.abs(sky - level)))
    signal = pixels - level
    weights = np.maximum(signal - 4 * noise, 0.) * (r < 19)
    total = weights.sum()
    if total <= 0:
        return None
    cx, cy = (weights * u).sum() / total, (weights * v).sum() / total
    center = np.array([x + cx, y + cy])
    if np.linalg.norm(center - predicted) > tolerance:
        return None
    #exclude nearby stars and damaged pixels
    cat = hdus["CAT"].data
    distances = np.hypot(cat["xwin"] - 1 - center[0], cat["ywin"] - 1 - center[1])
    near = distances < 24
    if (not 1 <= near.sum() <= 3 or np.any(distances[near] > 4)
            or not np.isfinite(distances).all()
            or not np.isin(cat["flag"][near], (0, 1)).all()
            or near.sum() > 1 and np.any(cat["flag"][near] != 1)):
        return None
    distance = np.hypot(u - cx, v - cy)
    if hdus["BPM"].section[box][distance < 18].any():
        return None
    #require a closed bright ring
    bins = distance.astype(int).ravel()
    profile = np.bincount(bins, weights=signal.ravel())[:16] / np.bincount(bins)[:16]
    peak = profile.argmax()
    if (not 4 <= peak <= 9 or profile[peak] < 25 * noise
            or signal[distance < 2].mean() > .5 * profile[peak]
            or weights[distance > peak + 6].sum() > .1 * total):
        return None
    ring = (distance >= peak - 1) & (distance < peak + 2)
    angles = np.arctan2(v[ring] - cy, u[ring] - cx)
    sectors = np.floor((angles + np.pi) * (6 / np.pi)).astype(int) % 12
    counts = np.bincount(sectors, minlength=12)
    if not counts.all():
        return None
    means = np.bincount(sectors, weights=signal[ring]) / counts
    if means.min() < max(12 * noise, .25 * means.max()) or signal.max() > 3.5 * profile[peak]:
        return None
    return center, profile / np.linalg.norm(profile)


def _field_shift(original, current):
    #vote for a common translation
    differences = current[None, :100, :] - original[:100, None, :]
    near = differences[np.max(np.abs(differences), axis=2) < 120]
    if len(near) < 6:
        return None
    bins, votes = np.unique(np.rint(near / 3), axis=0, return_counts=True)
    shift = bins[votes.argmax()] * 3
    #reject competing field translations
    if np.any((votes >= max(5, .8 * votes.max())) & (np.linalg.norm(bins * 3 - shift, axis=1) > 6)):
        return None
    for radius in (3., 1.5):
        close = np.linalg.norm(differences - shift, axis=2) < radius
        i, j = np.nonzero(close & (close.sum(axis=0) == 1) & (close.sum(axis=1)[:, None] == 1))
        if len(i) < 6:
            return None
        shift = np.median(differences[i, j], axis=0)
    field = original[i]
    if (np.linalg.svd(field - field.mean(axis=0), compute_uv=False).min() < 120
            or np.max(np.linalg.norm(differences[i, j] - shift, axis=1)) > 1.5):
        return None
    return shift


def _exposure_matches(first, current):
    exposure = float(first["EXPTIME"])
    other = float(current["EXPTIME"])
    if not (exposure > 0 and other > 0 and np.isfinite([exposure, other]).all()):
        return False
    if exposure == other:
        return True
    return (first.get("REQTIME") is not None and first["REQTIME"] == current.get("REQTIME")
            and abs(other - exposure) <= min(.25, .01 * exposure))


def catalog_motion(dataset, files, reference, target):
    """Require independent target and field matches, ignoring sky columns."""
    if (not files or len(files) > 320 or Path(reference).is_absolute() or ".." in Path(reference).parts
            or np.shape(target) != (2,) or not np.isfinite(target).all()):
        return {}
    invalid = (ValueError, KeyError, TypeError, OSError, IndexError, np.linalg.LinAlgError)
    keys = ("TELESCOP", "INSTRUME", "FILTER", "NAXIS1", "NAXIS2")
    try:
        with fits.open(dataset / reference, memmap=False) as hdus:
            _, header, _, _ = banzai_structure(hdus)
            if (str(header.get("WCSERR")) not in ("0", "0.0", "4")
                    or any(header.get(k) in (None, "") for k in keys)):
                return {}
            shape = (header["NAXIS1"], header["NAXIS2"])
            points = _sources(hdus, shape)
            if points is None:
                return {}
            origin = _target(hdus, points, target, 4)
            ring = None
            replace = False
            if origin is None:
                ring = _annular_target(hdus, target, 4)
                origin = ring[0] if ring is not None else _reference_detection(hdus, points, target)
                if origin is None:
                    return {}
                replace = ring is None
            field = points[np.linalg.norm(points - origin, axis=1) > 150]
    except invalid:
        return {}
    shifts = CatalogMotion()
    if replace and reference != files[0]:
        return shifts
    for name in files[:25] if replace else files:
        if name == reference or Path(name).is_absolute() or ".." in Path(name).parts:
            continue
        try:
            with fits.open(dataset / name, memmap=False) as hdus:
                _, current, _, _ = banzai_structure(hdus)
                if (str(current.get("WCSERR")) not in ("0", "0.0", "4") or not _exposure_matches(header, current)
                        or any(current.get(k) != header.get(k) for k in (*keys, "GAIN", "CCDGAIN"))):
                    continue
                points = _sources(hdus, shape)
                if points is None:
                    continue
                #exclude target from motion estimate
                shift = _field_shift(field, points[np.linalg.norm(points - origin, axis=1) > 125])
                if shift is None:
                    continue
                measured = None
                if ring is not None:
                    measured = _annular_target(hdus, origin + shift, 1.5)
                    if measured is None or measured[1] @ ring[1] < .9:
                        continue
                elif _target(hdus, points, origin + shift, 1.5) is None:
                    continue
                if replace:
                    #require a fresh independent plate solve
                    shifts.alternate = name
                    return shifts
                shifts.add(name, shift, measured)
        except invalid:
            continue
    if shifts:
        shifts.add(reference, (0., 0.), ring)
    return shifts
