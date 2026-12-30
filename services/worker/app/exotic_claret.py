"""optional fused flux calculation for wasm"""
import base64
import hashlib
import math
import sys
from types import FunctionType

import numpy as np


def _matching_angles(exports, values):
    import js
    address = exports.__heap_base.value
    js.Float64Array.new(exports.memory.buffer, address, len(values)).assign(values)
    return bool(exports.verify_angles(address, len(values)))


def _simd_kernel(imports):
    import js
    from pyodide.ffi import to_js
    from .exotic_claret_data import SIMD, SIMD_SHA256

    binary = base64.b64decode(SIMD, validate=True)
    if hashlib.sha256(binary).hexdigest() != SIMD_SHA256:
        return None
    source = to_js(binary)
    if not js.WebAssembly.validate(source):
        return None
    module = js.WebAssembly.Module.new(source)
    exports = js.WebAssembly.Instance.new(module, imports).exports
    #require exact agreement with interpreter acos
    values = np.linspace(.5, np.nextafter(1., 0.), 1024)
    return exports if _matching_angles(exports, values) else None


def claret_kernel():
    """isolated instance using numpy libm table"""
    import js
    from pyodide.ffi import to_js
    from pyodide_js import _module
    from pylightcurve.analysis.numerical_integration import gauss_table
    from .exotic_claret_data import WASM, WASM_SHA256

    binary = base64.b64decode(WASM, validate=True)
    if hashlib.sha256(binary).hexdigest() != WASM_SHA256:
        raise ValueError("Claret kernel digest mismatch")
    imports = js.Object.new()
    imports.env = js.Object.new()
    for name in ("acos", "asin", "atan", "exp", "sin", "cos", "tan"):
        symbol = "_" + name
        getattr(_module, symbol)(0.)  #resolve lazy binding once
        setattr(imports.env, name, getattr(_module, symbol))
    sample = np.linspace(-2., 2., 17)
    if np.exp(sample).tobytes() != np.array([_module._exp(float(v)) for v in sample]).tobytes():
        raise ValueError("Unexpected NumPy exponential implementation")
    try:
        exports = _simd_kernel(imports)
    except Exception:
        exports = None
    simd = exports is not None
    if not simd:
        module = js.WebAssembly.Module.new(to_js(binary))
        exports = js.WebAssembly.Instance.new(module, imports).exports
    memory = exports.memory
    pos = exports.__heap_base.value
    table = np.ascontiguousarray(gauss_table[3], dtype=np.float64)
    if table.shape != (2, 30):
        raise ValueError("Unexpected PyLightcurve quadrature table")
    js.Float64Array.new(memory.buffer, pos, table.size).assign(table.ravel())
    start = pos + table.nbytes

    def evaluate(u, p, z, orbit=None):
        needed = start + (2 if orbit else 1) * z.nbytes - memory.buffer.byteLength
        if needed > 0:
            memory.grow((needed + 65535) // 65536)
        view = js.Float64Array.new(memory.buffer, start, len(z))
        view.assign(z)
        args = (start, len(z), pos, float(p), float(p ** 2), *map(float, u))
        if orbit:
            period, ars, ecc, inc, omega, mid = map(float, orbit)
            ok = exports.transit(*args, period, ars, ecc, ecc ** 2, inc, omega, mid)
        else:
            ok = exports.claret(*args)
        if ok:
            result = np.empty_like(z)
            view.assign_to(result)
            return result
        return None

    def jacobian(packed, n):
        out = start + packed.nbytes
        needed = out + 7 * n * 8 - memory.buffer.byteLength
        if needed > 0:
            memory.grow((needed + 65535) // 65536)
        js.Float64Array.new(memory.buffer, start, packed.size).assign(packed)
        if exports.jacobian(start, n, pos, out):
            result = np.empty((5, n), dtype=np.float64)
            js.Float64Array.new(memory.buffer, out, result.size).assign_to(result.ravel())
            return result.T
        return None

    evaluate.jacobian = jacobian
    evaluate.simd = simd
    return evaluate


def with_globals(function, **overrides):
    return FunctionType(function.__code__, dict(function.__globals__, **overrides),
                        function.__name__, function.__defaults__, function.__closure__)


def fitted_solver(least_squares, approximate):
    try:
        from .exotic_trust import accelerated_trf
        trf = accelerated_trf(least_squares.__globals__["trf"])
    except (ImportError, KeyError):
        return with_globals(least_squares, approx_derivative=approximate)
    return with_globals(least_squares, approx_derivative=approximate, trf=trf)


def _bounded_steps(x, bounds, relative):
    """steps for bounded three point differences"""
    if type(bounds) not in (tuple, list) or len(bounds) != 2:
        return None
    limits = []
    for values in bounds:
        if type(values) is np.ndarray:
            if values.shape != x.shape or values.dtype != np.float64:
                return None
        elif (type(values) not in (tuple, list) or len(values) != len(x)
              or any(type(v) not in (float, int, np.float64) for v in values)):
            return None
        limits.append(np.asarray(values, dtype=np.float64).tolist())
    steps, sides = [], []
    for value, lo, hi in zip(x.tolist(), *limits, strict=True):
        if not lo < hi or not lo <= value <= hi:
            return None
        left, right = value - lo, hi - value
        if not math.isfinite(left) or not math.isfinite(right):
            return None
        delta = relative * max(abs(value), 1.)
        one_sided = False
        if left < delta or right < delta:
            #retain both distance tests from scipy
            room = min(left, right)
            delta = min(delta, .5 * max(left, right))
            if delta <= room:
                delta = room
            else:
                one_sided = True
                if right < left:
                    delta = -delta
        if delta == 0.:
            return None
        steps.append(delta)
        sides.append(one_sided)
    return np.array(steps), np.array(sides)


def bounded_derivative(approximate, dense):
    """accelerate the two pinned trf callbacks"""
    import scipy
    if (sys.platform != "emscripten" or scipy.__version__ != "1.12.0" or np.__version__ != "1.26.4"
            or "_eps_for_method" not in approximate.__globals__):
        return approximate
    dtype = np.dtype(np.float64)
    relative = float(approximate.__globals__["_eps_for_method"](dtype, dtype, "3-point"))
    witness = with_globals(approximate, _dense_difference=lambda fun, x, f, h, side, method: (h, side))
    verified = None

    expected_keys = {"f0", "bounds", "method", "rel_step", "args", "kwargs", "sparsity"}

    def derivative(fun, x0, *positional, **options):
        nonlocal verified
        f0 = options.get("f0")
        if (verified is not False and not positional and options.keys() == expected_keys
                and options["method"] == "3-point" and options["rel_step"] is options["sparsity"] is None
                and type(options["args"]) is tuple and not options["args"]
                and type(options["kwargs"]) is dict and not options["kwargs"]
                and type(x0) is type(f0) is np.ndarray and x0.shape in ((5,), (7,)) and f0.ndim == 1
                and x0.dtype == f0.dtype == dtype and np.geterr()["under"] == "ignore" and np.isfinite(f0).all()):
            steps = _bounded_steps(x0, options["bounds"], relative)
            if steps is not None:
                if verified is None:
                    #check the first actual difference
                    expected = witness(fun, x0, **options)
                    verified = all(a.dtype == b.dtype and a.tobytes() == b.tobytes()
                                   for a, b in zip(expected, steps, strict=True))
                if verified:
                    return dense(fun, x0, f0, *steps, "3-point")
        return approximate(fun, x0, *positional, **options)

    return derivative


def accelerated_transit(transit):
    """share exact flux integration across fits"""
    if sys.platform != "emscripten":
        return transit
    try:
        pytransit = transit.__globals__["pytransit"]
        original = pytransit.__globals__["transit_flux_drop"]
        kernel = claret_kernel()
        #verify interpreter math bindings and sum order
        z = np.linspace(0., 1.2, 137)
        u = [.4, -.15, .35, -.1]
        if kernel(u, .13, z).tobytes() != original(u, .13, z).tobytes():
            return transit
        t = 2460717.074 + np.linspace(-.1, .1, 137)
        for ecc in (0., .13):
            orbit = (1.354, 5.5, ecc, 87., 114., 2460717.074)
            if kernel(u, .13, t, orbit).tobytes() != pytransit(u, .13, *orbit, t).tobytes():
                return transit
    except Exception:
        return transit

    def model(u, p, period, ars, ecc, inc, omega, mid, t, method="claret", precision=3):
        nonlocal kernel
        orbit = (period, ars, ecc, inc, omega, mid)
        if (kernel is not None and method == "claret" and precision == 3
                and type(t) is np.ndarray and t.ndim == 1 and t.dtype == np.float64
                and t.flags.c_contiguous and 1 < len(t) <= 100_000
                and type(p) in (float, np.float64) and 1e-8 < p < .5
                and all(type(v) in (float, np.float64) or type(v) is int and v == 0 for v in orbit)
                and period > 0 and ars > 0 and 0 <= ecc < 1
                and len(u) == 4 and all(type(v) in (float, np.float64) for v in u)):
            try:
                result = kernel(u, p, t, orbit)
                if result is not None:
                    return result
            except Exception:
                kernel = None
        return pytransit(u, p, *orbit, t, method=method, precision=precision)

    accelerated = with_globals(transit, pytransit=model)
    accelerated.jacobian = kernel.jacobian
    return accelerated


_FREE_KEYS = ("rprs", "tmid", "inc", "a1", "a2")


def _candidate_inputs(fit):
    """pack inputs for this candidate only"""
    if (type(fit.bounds) is not dict or tuple(fit.bounds) != _FREE_KEYS or type(fit.prior) is not dict
            or type(fit.time) is not np.ndarray or fit.time.ndim != 1 or np.geterr()["under"] != "ignore"):
        return None
    n = len(fit.time)
    fields = (fit.time, fit.data, fit.dataerr, fit.airmass)
    if not 5 < n <= 50_000 or any(
            type(v) is not np.ndarray or v.shape != (n,) or v.dtype != np.float64 for v in fields):
        return None
    fixed = [fit.prior[name] for name in ("u0", "u1", "u2", "u3", "per", "ars", "ecc", "omega")]
    if not all(type(v) in (float, np.float64) or type(v) is int and v == 0 for v in fixed):
        return None
    if not (fixed[4] > 0 and fixed[5] > 0 and 0 <= fixed[6] < 1):
        return None
    packed = np.empty(27 + 6 * n, dtype=np.float64)
    packed[:9] = (*fixed[:7], fixed[6] ** 2, fixed[7])
    packed[9:14] = np.nan
    packed[27 + n:-n].reshape(4, n)[:] = fields
    return packed


def _candidate_derivative(fit, packed, jacobian, original, transit):
    n = len(fit.time)

    def remember(times, values):
        model = transit(times, values)
        if times is fit.time and values is fit.prior:
            packed[9:14] = [values[name] for name in _FREE_KEYS]
            packed[-n:] = model
        else:
            packed[9:14] = np.nan
        return model

    def dense(fun, x0, f0, h, use_one_sided, method):
        nonlocal jacobian
        if (jacobian is not None and method == "3-point" and x0.shape == (5,)
                and h.shape == (5,) and f0.shape == (n,) and use_one_sided.shape == (5,)
                and x0.dtype == h.dtype == f0.dtype == np.float64
                and packed[9:14].tobytes() == x0.tobytes()):
            try:
                packed[14:19] = h
                packed[19:24] = use_one_sided
                p, step = x0[0], h[0]
                p1, p2 = (p + step, p + 2 * step) if use_one_sided[0] else (p - step, p + step)
                packed[24:27] = p1 ** 2, p2 ** 2, p ** 2
                packed[27:27 + n] = f0
                result = jacobian(packed, n)
            except Exception:
                jacobian = result = None
            if result is not None:
                #retain final perturbed parameters like exotic
                last = x0 + 0.
                last[-1] += (2 if use_one_sided[-1] else 1) * h[-1]
                fit.prior.update(zip(_FREE_KEYS, last))
                return result
        return original(fun, x0, f0, h, use_one_sided, method)

    return dense, remember


def accelerated_lm(fit_lm):
    """cache the preliminary model separately"""
    transit = fit_lm.__globals__.get("transit")
    model = accelerated_transit(transit)
    if model is transit:
        return fit_lm
    from .exotic_transit_cache import ExactTransitModels
    baseline = with_globals(fit_lm, transit=ExactTransitModels(model))
    import scipy
    from scipy.optimize import least_squares
    if (scipy.__version__ != "1.12.0" or fit_lm.__globals__.get("least_squares") is not least_squares
            or fit_lm.__qualname__ != "lc_fitter.fit_LM"):
        return baseline
    derivative = least_squares.__globals__.get("approx_derivative")
    if not isinstance(derivative, FunctionType) or "_dense_difference" not in derivative.__globals__:
        return baseline
    original = derivative.__globals__["_dense_difference"]

    def fit(self):
        packed = _candidate_inputs(self)
        if packed is None:
            return baseline(self)
        dense, transit = _candidate_derivative(self, packed, model.jacobian, original, baseline.__globals__["transit"])
        approximate = bounded_derivative(derivative, dense)
        solver = fitted_solver(least_squares, approximate)
        return with_globals(baseline, least_squares=solver, transit=transit)(self)

    return fit
