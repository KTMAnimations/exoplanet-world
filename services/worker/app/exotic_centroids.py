"""fit masked wings with finite samples only"""
import ast
from functools import lru_cache, wraps
import importlib.util
import logging
from pathlib import Path
import sys
from types import FunctionType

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
    """first image cannot initialize star photometry"""


def initial_target_measurement(centroid, data, position, *args, **kwargs):
    """target initialization shared by reduction and advisory"""
    try:
        return centroid(data, position, 0, *args, **kwargs)
    except (ValueError, RuntimeError, FloatingPointError):
        return np.full(7, np.nan)


def target_measurement_available(parameters):
    #keep cli init decision, no extra thresholds
    return bool(np.isfinite(parameters[0]))


@lru_cache(maxsize=1)
def _upstream_centroid_code():
    """load pinned bodies without catalogue startup"""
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


def centroid_kernel():
    """evaluate scipy differences using interpreter math"""
    import base64
    import hashlib
    import js
    from pyodide.ffi import to_js
    from pyodide_js import _module
    from .exotic_centroid_data import WASM, WASM_SHA256

    binary = base64.b64decode(WASM, validate=True)
    if hashlib.sha256(binary).hexdigest() != WASM_SHA256:
        raise ValueError("Centroid kernel digest mismatch")
    imports = js.Object.new()
    imports.env = js.Object.new()
    for name in ("pow", "exp", "sin", "cos"):
        symbol = "_" + name
        args = (1., 2.) if name == "pow" else (0.,)
        getattr(_module, symbol)(*args)  #resolve lazy math binding
        setattr(imports.env, "power" if name == "pow" else name, getattr(_module, symbol))
    module = js.WebAssembly.Module.new(to_js(binary))
    exports = js.WebAssembly.Instance.new(module, imports).exports
    start = exports.__heap_base.value
    exports.memory.grow(2)  #space for eleven pixel arrays
    memory = exports.memory.buffer

    def evaluate(packed, n):
        if not 2 <= n <= 961 or packed.shape != (21 + 4 * n,) or packed.dtype != np.float64:
            return None
        out = start + packed.nbytes
        js.Float64Array.new(memory, start, packed.size).assign(packed)
        if exports.jacobian(start, n, out):
            result = np.empty((7, n), dtype=np.float64)
            js.Float64Array.new(memory, out, result.size).assign_to(result.ravel())
            return result.T
        return None
    return evaluate


def accelerated_centroid(original):
    """leave weighting and all solver decisions upstream"""
    if sys.platform != "emscripten" or not isinstance(original, FunctionType):
        return original
    try:
        import scipy
        from .exotic_claret import bounded_derivative, fitted_solver, with_globals
        if (scipy.__version__ != "1.12.0" or original.__module__ != "exotic.exotic"
                or original.__qualname__ != "fit_centroid" or original.__globals__.get("least_squares") is not least_squares):
            return original
        psf = original.__defaults__[0]
        if psf.__name__ != "gaussian_psf" or original.__globals__.get("gaussian_psf") is not psf:
            return original
        approximate = least_squares.__globals__["approx_derivative"]
        standard = approximate.__globals__["_dense_difference"]
        kernel = centroid_kernel()
    except Exception:
        return original
    verified = set()

    def solve(fn, *args, **kwargs):
        layout = fn.__code__.co_freevars
        if (kernel is None or kwargs.get("method") != "trf" or np.geterr()["under"] != "ignore"
                or layout not in (("psf_function", "subarray", "xv", "yv"), ("psf", "values", "x", "y"))):
            return least_squares(fn, *args, **kwargs)
        model, data, xv, yv = (cell.cell_contents for cell in fn.__closure__)
        n = data.size
        if (model is not psf or not 2 <= n <= 961 or type(data) is not np.ndarray
                or data.dtype.kind != "f" or data.itemsize not in (4, 8)
                or xv.shape != data.shape or yv.shape != data.shape):
            return least_squares(fn, *args, **kwargs)
        packed = np.empty(21 + 4 * n, dtype=np.float64)
        packed[21:-n].reshape(3, n)[:] = xv.ravel(), yv.ravel(), data.ravel()

        def dense(fun, x0, f0, h, use_one_sided, method):
            nonlocal kernel
            if (kernel is not None and method == "3-point" and x0.shape == h.shape == use_one_sided.shape == (7,)
                    and f0.shape == (n,) and x0.dtype == h.dtype == f0.dtype == np.float64):
                try:
                    packed[:21].reshape(3, 7)[:] = x0, h, use_one_sided
                    packed[-n:] = f0
                    result = kernel(packed, n)
                except Exception:
                    kernel = result = None
                if result is not None:
                    if layout in verified:
                        return result
                    #verify masked and complete stars independently
                    expected = standard(fun, x0, f0, h, use_one_sided, method)
                    if result.tobytes() == expected.tobytes():
                        verified.add(layout)
                    else:
                        kernel = None
                    return expected
            return standard(fun, x0, f0, h, use_one_sided, method)

        derivative = bounded_derivative(approximate, dense)
        solver = fitted_solver(least_squares, derivative)
        return solver(fn, *args, **kwargs)
    accelerated = with_globals(original, least_squares=solve)
    accelerated._masked_wings = with_globals(fit_masked_wings, least_squares=solve)
    return accelerated


def _fit_ring(measure, data, pos, ring, patch, xv, yv):
    from .exotic_claret import with_globals

    center, radius = np.asarray(ring[:2]), ring[2]
    missing = np.full(7, np.nan)
    if not 4 <= radius <= 9 or np.linalg.norm(center - pos) > 5.5:
        return missing
    #check the staged pixels too
    distance = np.hypot(xv - center[0], yv - center[1])
    sky = patch[distance >= 13]
    level = np.median(sky)
    peak = np.mean(patch[(distance >= radius) & (distance < radius + 1)]) - level
    if peak <= 10 * np.median(np.abs(sky - level)) or np.mean(patch[distance < 2]) - level > .5 * peak:
        return missing
    solver = measure.__globals__["least_squares"]
    accepted = False

    def seeded(fn, *args, **kwargs):
        nonlocal accepted
        #start across the measured ring
        x0 = kwargs["x0"]
        kwargs["x0"] = [*center, x0[2], radius, radius, *x0[5:]]
        result = solver(fn, *args, **kwargs)
        width = result.x[3:5]
        accepted = (kwargs.get("method") == "trf" and result.success and np.isfinite(result.x).all() and result.x[2] > 0
                    and np.linalg.norm(result.x[:2] - center) <= 1.5
                    and (width >= .5 * radius).all() and (width <= 2 * radius).all())
        return result

    #retain exotic weights and fit bounds
    fitted = with_globals(measure, least_squares=seeded)(data, pos, 0)
    if not accepted or not np.isfinite(fitted).all() or np.linalg.norm(fitted[:2] - center) > 1.5:
        return missing
    return fitted


def guarded_centroid(original, mesh_box, status, *, rings=None):
    measure = accelerated_centroid(original)
    fit_wings = fit_masked_wings if measure is original else measure._masked_wings

    @wraps(original)
    def fit(data, pos, starIndex, *args, **kwargs):
        #match upstream box argument
        box = kwargs.get("box", args[1] if len(args) > 1 else 15)
        xv, yv = mesh_box(pos, box, maxx=data.shape[1], maxy=data.shape[0])
        patch = data[yv, xv]
        if rings and starIndex == 0 and not args and not kwargs:
            ring = rings.get(Path(str(status.filename)).name)
            if ring is not None:
                if patch.shape != (31, 31) or not np.isfinite(patch).all():
                    return np.full(7, np.nan)
                return _fit_ring(measure, data, pos, ring, patch, xv, yv)
        if patch.size and not np.isfinite(patch).all():
            psf = kwargs.get("psf_function", args[0] if args else original.__defaults__[0])
            parameters = fit_wings(data, pos, xv, yv, box, psf)
            if parameters is not None:
                fit.masked_fits += 1
                return parameters
            name = "Target" if starIndex == 0 else f"Comparison {starIndex}"
            filename = str(status.filename)
            message = f"{name} measurement unavailable in {Path(filename).name}: its core is masked or its remaining pixels cannot support a Gaussian fit."
            if starIndex == 0 and status.filenameList and filename == str(status.filenameList[0]):
                raise NonFiniteReferenceStar(message + " Exclude the earliest frame before retrying.")
            code = "masked_target" if starIndex == 0 else f"masked_comp{starIndex}"
            if code not in status.statusByFilename.get(filename, {}):
                status._logError(code, message)
            return np.full(7, np.nan)
        return measure(data, pos, starIndex, *args, **kwargs)
    fit.masked_fits = 0
    return fit
