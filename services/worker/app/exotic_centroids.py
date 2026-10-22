"""Keep native finite fits; fit masked wings without inventing detector pixels.

Masked central pixels remain missing measurements. With an intact core, use the
same Gaussian and bounds on finite samples only. Its fitted center avoids a
flux-weighted centroid's displacement toward the unmasked side of a window.
"""
import ast
from functools import lru_cache, wraps
import importlib.util
import logging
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


def initial_target_measurement(centroid, data, position, *args, **kwargs):
    """The target-initialization attempt shared by reduction and its advisory."""
    try:
        return centroid(data, position, 0, *args, **kwargs)
    except (ValueError, RuntimeError, FloatingPointError):
        return np.full(7, np.nan)


def target_measurement_available(parameters):
    # Preserve the pinned CLI's initialization decision, without extra quality
    # thresholds on flux, SNR, shape, or the remaining fitted parameters.
    return bool(np.isfinite(parameters[0]))


@lru_cache(maxsize=1)
def _upstream_centroid_code():
    """Load original pinned bodies without the CLI's catalogue startup I/O."""
    source = Path(importlib.util.find_spec("exotic.exotic").origin)
    names = {"gaussian_psf", "mesh_box", "fit_centroid"}
    body = [node for node in ast.parse(source.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name in names]
    if {node.name for node in body} != names:
        raise RuntimeError("The pinned EXOTIC target-fitting functions are unavailable")
    return compile(ast.Module(body=body, type_ignores=[]), str(source), "exec")


def reference_target_fitter(filename):
    from exotic.plate_status import PlateStatus
    log = logging.getLogger(__name__)
    status = PlateStatus(lambda message, **_options: log.debug(message))
    status.initializeFilenames([filename])
    status.setCurrentFilename(filename)
    namespace = {"np": np, "least_squares": least_squares, "log": log, "plateStatus": status}
    exec(_upstream_centroid_code(), namespace)
    return guarded_centroid(namespace["fit_centroid"], namespace["mesh_box"], status)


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
