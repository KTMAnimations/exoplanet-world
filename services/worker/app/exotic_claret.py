"""optional fused flux calculation for wasm"""
import base64
import hashlib
import sys
from types import FunctionType

import numpy as np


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
    for name in ("acos", "asin", "sin", "cos"):
        symbol = "_" + name
        getattr(_module, symbol)(0.)  #resolve lazy binding once
        setattr(imports.env, name, getattr(_module, symbol))
    module = js.WebAssembly.Module.new(to_js(binary))
    exports = js.WebAssembly.Instance.new(module, imports).exports
    memory = exports.memory
    pos = exports.__heap_base.value
    table = np.ascontiguousarray(gauss_table[3], dtype=np.float64)
    if table.shape != (2, 30):
        raise ValueError("Unexpected PyLightcurve quadrature table")
    js.Float64Array.new(memory.buffer, pos, table.size).assign(table.ravel())
    start = pos + table.nbytes

    def evaluate(u, p, z):
        needed = start + z.nbytes - memory.buffer.byteLength
        if needed > 0:
            memory.grow((needed + 65535) // 65536)
        view = js.Float64Array.new(memory.buffer, start, len(z))
        view.assign(z)
        if exports.claret(start, len(z), pos, float(p), float(p ** 2), *map(float, u)):
            result = np.empty_like(z)
            view.assign_to(result)
            return result
        return None

    return evaluate


def with_globals(function, **overrides):
    return FunctionType(function.__code__, dict(function.__globals__, **overrides),
                        function.__name__, function.__defaults__, function.__closure__)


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
    except Exception:
        return transit

    def flux(u, p, z, method="claret", precision=3):
        nonlocal kernel
        if (kernel is not None and method == "claret" and precision == 3
                and type(z) is np.ndarray and z.ndim == 1 and z.dtype == np.float64
                and z.flags.c_contiguous and 1 < len(z) <= 100_000
                and type(p) in (float, np.float64) and 1e-8 < p < .5
                and len(u) == 4 and all(type(v) in (float, np.float64) for v in u)):
            try:
                result = kernel(u, p, z)
                if result is not None:
                    return result
            except Exception:
                kernel = None
        return original(u, p, z, method=method, precision=precision)

    orbit = with_globals(pytransit, transit_flux_drop=flux)
    return with_globals(transit, pytransit=orbit)


def accelerated_lm(fit_lm):
    """cache the preliminary model separately"""
    transit = fit_lm.__globals__.get("transit")
    model = accelerated_transit(transit)
    if model is transit:
        return fit_lm
    from .exotic_transit_cache import ExactTransitModels
    return with_globals(fit_lm, transit=ExactTransitModels(model))
