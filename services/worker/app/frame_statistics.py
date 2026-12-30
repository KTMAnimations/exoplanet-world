"""exact statistics with bounded browser memory"""
import base64
from functools import lru_cache
import hashlib
import math
import sys

import numpy as np


_CHUNK = 524288
_CAPACITY = 1048576


def _compile():
    import js
    from pyodide.ffi import to_js
    from .frame_statistics_data import WASM, WASM_SHA256

    binary = base64.b64decode(WASM, validate=True)
    if hashlib.sha256(binary).hexdigest() != WASM_SHA256:
        raise ValueError("Frame statistics kernel digest mismatch")
    module = js.WebAssembly.Module.new(to_js(binary))
    exports = js.WebAssembly.Instance.new(module).exports
    memory, start = exports.memory, exports.__heap_base.value
    stats = start + _CHUNK * 8
    output = stats + 6 * 8
    needed = output + _CAPACITY * 8 - memory.buffer.byteLength
    if needed > 0:
        memory.grow((needed + 65535) // 65536)
    tile = js.Float64Array.new(memory.buffer, start, _CHUNK)
    summary = js.Float64Array.new(memory.buffer, stats, 6)
    candidates = js.Float64Array.new(memory.buffer, output, _CAPACITY)

    def measure(values):
        sample = values[::max(1, values.size // 65536)]
        sample = sample[np.isfinite(sample)]
        if sample.size < 256:
            return None
        ranks = [int(sample.size * p) for p in (.49, .51)]
        median = 0.
        for deviation in (0, 1):
            #sample only chooses candidate bounds
            low, high = np.partition(sample, ranks)[ranks]
            if low == high:
                return None
            summary.fill(0)
            summary[4], summary[5] = math.inf, -math.inf
            for index in range(0, values.size, _CHUNK):
                block = values[index:index + _CHUNK]
                tile.subarray(0, block.size).assign(block)
                if not exports.band(start, block.size, float(low), float(high), deviation, median,
                                    stats, output, _CAPACITY):
                    return None
            count, below, used = (int(summary[i]) for i in range(3))
            left, right = (count - 1) // 2 - below, count // 2 - below
            #prove both exact ranks before selection
            if left < 0 or right >= used or used >= count // 3:
                return None
            middle = np.empty(used, dtype=np.float64)
            candidates.subarray(0, used).assign_to(middle)
            middle.partition([left, right])
            center = float(np.mean(middle[left:right + 1]))
            if not math.isfinite(center):
                return None
            if deviation:
                return (*extrema, median, 1.4826 * center)
            median = center
            extrema = count, float(summary[4]), float(summary[5]), int(summary[3])
            #preserve numpy signed zero reductions
            if extrema[1] == 0 or extrema[2] == 0:
                return None
            sample = np.abs(sample - median)

    return measure


@lru_cache(maxsize=1)
def _verified_kernel():
    try:
        measure = _compile()
        probe = np.arange(4099, dtype=float) - 173.
        probe[:3] = np.nan, np.inf, -np.inf
        probe[-2] = probe[-1]
        finite = probe[3:]
        median = np.median(finite)
        expected = (finite.size, finite.min(), finite.max(), 2, median, 1.4826 * np.median(np.abs(finite - median)))
        if np.asarray(measure(probe)).tobytes() == np.asarray(expected).tobytes():
            return measure
    except Exception:
        pass  #keep the numpy implementation
    return None


def frame_statistics(data):
    if (sys.platform != "emscripten" or data.dtype != np.float64 or data.ndim != 2
            or not data.flags.c_contiguous or not 1048576 <= data.size <= 4096 * 4112):
        return None
    measure = _verified_kernel()
    if measure is not None:
        try:
            return measure(data.ravel())
        except Exception:
            pass  #optional acceleration never blocks review
    return None
