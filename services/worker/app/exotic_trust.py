"""exact dense trust-region steps for small bounded fits"""
import base64
from functools import lru_cache
import hashlib
import sys

import numpy as np


def trust_kernel():
    import js
    from pyodide.ffi import to_js
    from pyodide_js import _module
    from .exotic_trust_data import WASM, WASM_SHA256

    binary = base64.b64decode(WASM, validate=True)
    if hashlib.sha256(binary).hexdigest() != WASM_SHA256:
        raise ValueError("Trust-region kernel digest mismatch")
    imports = js.Object.new()
    imports.env = js.Object.new()
    _module._pow(1., 2.)  #resolve lazy math binding
    imports.env.power = _module._pow
    module = js.WebAssembly.Module.new(to_js(binary))
    exports = js.WebAssembly.Instance.new(module, imports).exports
    start, memory = exports.__heap_base.value, exports.memory.buffer
    buffers = {}
    for n in (5, 7):
        size = n * n + 2 * n
        buffers[n] = (np.empty(size), js.Float64Array.new(memory, start, size),
                      js.Float64Array.new(memory, start, n + 1))

    def solve(n, m, uf, s, v, delta, alpha):
        packed, source, output = buffers[n]
        packed[:n], packed[n:2*n], packed[2*n:] = uf, s, v.ravel()
        source.assign(packed)
        iterations = exports.trust(start, n, m, float(delta), float(alpha))
        if iterations < 0:
            return None
        result = np.empty(n + 1)
        output.assign_to(result)
        return result[1:].copy(), result[0] if iterations else 0., iterations
    return solve


def _matches(actual, expected):
    return (actual is not None and actual[0].shape == expected[0].shape
            and actual[0].tobytes() == expected[0].tobytes()
            and type(actual[1]) is type(expected[1])
            and np.float64(actual[1]).tobytes() == np.float64(expected[1]).tobytes()
            and actual[2] == expected[2])


def checked_step(original, kernel):
    #verify both ranks before any reuse
    for n in (5, 7):
        u = np.arange(1., n + 1.)
        v = np.eye(n) - 2. * np.outer(u, u) / u.dot(u)
        s = np.arange(float(n), 0., -1.)
        for radius, smallest in ((100., 1.), (.015, .003), (.2, 0.)):
            s[-1] = smallest
            args = n, 79, u, s, v, radius, 0.
            if not _matches(kernel(*args), original(*args)):
                return original

    verified = set()

    def step(n, m, uf, s, V, Delta, initial_alpha=None, *args, **kwargs):
        nonlocal kernel
        if (kernel is not None and not args and not kwargs and type(n) is type(m) is int
                and n in (5, 7) and n <= m <= 50_000 and type(uf) is type(s) is type(V) is np.ndarray
                and uf.shape == s.shape == (n,) and V.shape == (n, n)
                and uf.dtype == s.dtype == V.dtype == np.float64
                and uf.flags.c_contiguous and s.flags.c_contiguous and V.flags.c_contiguous
                and type(Delta) in (float, np.float64) and type(initial_alpha) in (float, np.float64)
                and np.geterr()["under"] == "ignore"):
            try:
                result = kernel(n, m, uf, s, V, Delta, initial_alpha)
            except Exception:
                kernel = result = None
            if result is not None:
                if n in verified:
                    return result
                expected = original(n, m, uf, s, V, Delta, initial_alpha)
                if _matches(result, expected):
                    verified.add(n)
                else:
                    kernel = None
                return expected
        return original(n, m, uf, s, V, Delta, initial_alpha, *args, **kwargs)
    return step


@lru_cache(maxsize=1)
def accelerated_trf(trf):
    """leave decomposition and step acceptance in scipy"""
    try:
        import scipy
        from .exotic_claret import with_globals
        if (sys.platform != "emscripten" or scipy.__version__ != "1.12.0" or np.__version__ != "1.26.4"
                or trf.__module__ != "scipy.optimize._lsq.trf"):
            return trf
        bounded = trf.__globals__["trf_bounds"]
        original = bounded.__globals__["solve_lsq_trust_region"]
        if original.__module__ != "scipy.optimize._lsq.common":
            return trf
        step = checked_step(original, trust_kernel())
        if step is not original:
            return with_globals(trf, trf_bounds=with_globals(bounded, solve_lsq_trust_region=step))
    except Exception:
        pass  #use unmodified scipy on failure
    return trf
