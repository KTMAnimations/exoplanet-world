"""Verify relative motion using BANZAI pixel detections."""
from pathlib import Path

import numpy as np
from astropy.io import fits

from .lco_pixels import banzai_structure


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
        return None
    return center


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
            if origin is None:
                return {}
            field = points[np.linalg.norm(points - origin, axis=1) > 150]
    except invalid:
        return {}
    shifts = {}
    for name in files:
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
                if shift is not None and _target(hdus, points, origin + shift, 1.5) is not None:
                    shifts[name] = tuple(map(float, shift))
        except invalid:
            continue
    if shifts:
        shifts[reference] = (0., 0.)
    return shifts
