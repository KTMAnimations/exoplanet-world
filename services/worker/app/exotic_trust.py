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
    try:
        picker = _selection(exports)
    except Exception:
        picker = None  #keep the smaller solver available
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
    solve.choose = picker
    return solve


def _selection(exports):
    import js
    #grow before creating any views
    exports.memory.grow(8)
    start, memory = exports.__heap_base.value, exports.memory.buffer
    slots = {}

    def choose(x, J_h, diag_h, g_h, p, p_h, d, Delta, lb, ub, theta):
        m, n = J_h.shape
        if n not in (5, 7) or not n <= m <= 8192 or not 0. < Delta < 1e120:
            return None
        slot = slots.get(n)
        if slot is None or slot[0].shape[0] != m + 8:
            packed = np.empty((m + 8, n), dtype=np.float64)
            source = js.Float64Array.new(memory, start, packed.size)
            result = js.Float64Array.new(memory, start, 5 * n)
            slot = slots[n] = packed, source, result, np.empty(5 * n, dtype=np.float64)
        packed, source, result, output = slot
        packed[:8] = x, diag_h, g_h, p, p_h, d, lb, ub
        packed[8:] = J_h
        source.assign(packed.ravel())
        choice = exports.choose(start, n, m, float(Delta), float(Delta ** 2), float(theta))
        if choice < 0:
            return None
        result.assign_to(output)
        return choice, output

    return choose


def _matches(actual, expected):
    return (actual is not None and actual[0].shape == expected[0].shape
            and actual[0].tobytes() == expected[0].tobytes()
            and type(actual[1]) is type(expected[1])
            and np.float64(actual[1]).tobytes() == np.float64(expected[1]).tobytes()
            and actual[2] == expected[2])


def _selected_arrays(choice, output, p, p_h):
    n = p.size
    #preserve aliases and in-place updates
    if choice <= 1:
        result = p, p_h, output[0]
    else:
        result = output[1:n+1].copy(), output[n+1:2*n+1].copy(), output[0]
    if choice:
        p[:] = output[3*n:4*n]
        p_h[:] = output[4*n:]
    return result


def _same_selection(actual, expected, p1, p2):
    return (all(type(a) is type(b) and a.tobytes() == b.tobytes()
                for a, b in zip((*actual, *p1), (*expected, *p2), strict=True))
            and all((a is u) == (b is v) for a, b, u, v in zip(actual[:2], expected[:2], p1, p2, strict=True)))


def checked_selection(original, kernel):
    """verify each returned direction against scipy"""
    verified = set()
    dtype = np.dtype(np.float64)

    def select(x, J_h, diag_h, g_h, p, p_h, d, Delta, lb, ub, theta):
        nonlocal kernel
        vectors = x, diag_h, g_h, p, p_h, d, lb, ub
        if (kernel is not None and type(J_h) is np.ndarray and J_h.ndim == 2 and J_h.dtype == dtype
                and J_h.flags.c_contiguous and J_h.shape[1] in (5, 7)
                and all(type(v) is np.ndarray and v.shape == (J_h.shape[1],) and v.dtype == dtype for v in vectors)
                and p.flags.writeable and p_h.flags.writeable and p.flags.owndata and p_h.flags.owndata
                and p is not p_h and type(Delta) in (float, np.float64) and type(theta) in (float, np.float64)
                and np.geterr()["under"] == "ignore"):
            try:
                choice = kernel(x, J_h, diag_h, g_h, p, p_h, d, Delta, lb, ub, theta)
                if choice is not None:
                    key = p.size, choice[0]
                    if key in verified:
                        return _selected_arrays(*choice, p, p_h)
                    probes = p.copy(), p_h.copy()
                    actual = _selected_arrays(*choice, *probes)
            except Exception:
                kernel = choice = None
            if choice is not None:
                expected = original(x, J_h, diag_h, g_h, p, p_h, d, Delta, lb, ub, theta)
                if _same_selection(actual, expected, probes, (p, p_h)):
                    verified.add(key)
                else:
                    kernel = None
                return expected
        return original(x, J_h, diag_h, g_h, p, p_h, d, Delta, lb, ub, theta)

    return select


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
        kernel = trust_kernel()
        step = checked_step(original, kernel)
        if step is not original:
            terms = dict(solve_lsq_trust_region=step)
            choose = getattr(kernel, "choose", None)
            select = bounded.__globals__["select_step"]
            if choose is not None and select.__module__ == trf.__module__:
                terms["select_step"] = checked_selection(select, choose)
            return with_globals(trf, trf_bounds=with_globals(bounded, **terms))
    except Exception:
        pass  #use unmodified scipy on failure
    return trf
