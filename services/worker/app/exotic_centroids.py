"""Keep native finite fits; fit masked wings without inventing detector pixels.

Masked central pixels remain missing measurements. With an intact core, use the
same Gaussian and bounds on finite samples only. Its fitted center avoids a
flux-weighted centroid's displacement toward the unmasked side of a window.
"""
from functools import wraps
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares


def intact_core(data, position):
    x, y = np.rint(position).astype(int)
    if x < 2 or y < 2 or x + 2 >= data.shape[1] or y + 2 >= data.shape[0]:
        return False
    return bool(np.isfinite(data[y-2:y+3, x-2:x+3]).all())


def fit_masked_wings(data, pos, xv, yv, box, psf):
    if not intact_core(data, pos):
        return None
    patch = data[yv, xv]
    valid = np.isfinite(patch)
    if np.count_nonzero(valid) < 32:
        return None
    x, y, values = xv[valid], yv[valid], patch[valid]
    low, high = float(values.min()), float(values.max())
    if high <= low:
        return None
    initial = [*pos, high - low, 1, 1, 0, low]
    lower = [pos[0] - box * .5, pos[1] - box * .5, 0, .5, .5, -np.pi / 4, low - 1]
    upper = [pos[0] + box * .5, pos[1] + box * .5, 1e7, 20, 20, np.pi / 4, high + 1]
    try:
        result = least_squares(lambda parameters: values - psf(x, y, *parameters),
                               x0=initial, bounds=(lower, upper), jac="3-point", xtol=None, method="trf")
    except (ValueError, RuntimeError, FloatingPointError):
        return None
    if not result.success or not np.isfinite(result.x).all() or not intact_core(data, result.x[:2]):
        return None
    return result.x


class NonFiniteReferenceStar(ValueError):
    """The first image cannot initialize a selected star's photometry."""


def guarded_centroid(original, mesh_box, status):
    @wraps(original)
    def fit(data, pos, starIndex, *args, **kwargs):
        # Match the upstream box argument, including its positional form.
        box = kwargs.get("box", args[1] if len(args) > 1 else 15)
        xv, yv = mesh_box(pos, box, maxx=data.shape[1], maxy=data.shape[0])
        patch = data[yv, xv]
        if patch.size and not np.isfinite(patch).all():
            psf = kwargs.get("psf_function", args[0] if args else original.__defaults__[0])
            parameters = fit_masked_wings(data, pos, xv, yv, box, psf)
            if parameters is not None:
                fit.masked_fits += 1
                return parameters
            name = "Target" if starIndex == 0 else f"Comparison {starIndex}"
            filename = str(status.filename)
            message = f"{name} measurement unavailable in {Path(filename).name}: its core is masked or its remaining pixels cannot support a Gaussian fit."
            if status.filenameList and filename == str(status.filenameList[0]):
                raise NonFiniteReferenceStar(message + (" Exclude the earliest frame before retrying." if starIndex == 0 else " Exclude the earliest frame or replace this comparison before retrying."))
            code = "masked_target" if starIndex == 0 else f"masked_comp{starIndex}"
            if code not in status.statusByFilename.get(filename, {}):
                status._logError(code, message)
            return np.full(7, np.nan)
        return original(data, pos, starIndex, *args, **kwargs)
    fit.masked_fits = 0
    return fit
