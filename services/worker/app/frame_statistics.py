"""exact statistics with bounded browser memory"""
import base64
from functools import lru_cache
import hashlib
import math
import sys

import numpy as np


_CHUNK = 524288
_CAPACITY = 1048576
_MAX_PEAKS = 65536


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

    #share existing scratch with statistics
    positions = js.Int32Array.new(memory.buffer, output, _MAX_PEAKS)

    def above(values, threshold):
        used = 0
        for index in range(0, values.size, _CHUNK):
            block = values[index:index + _CHUNK]
            tile.subarray(0, block.size).assign(block)
            used = exports.above(start, block.size, threshold, index, output, used, _MAX_PEAKS)
            if not 0 <= used <= _MAX_PEAKS:
                return None
        result = np.empty(used, dtype=np.int32)
        positions.subarray(0, used).assign_to(result)
        return result

    return measure, above


@lru_cache(maxsize=1)
def _verified_kernel():
    try:
        measure, above = _compile()
        probe = np.arange(4099, dtype=float) - 173.
        probe[:3] = np.nan, np.inf, -np.inf
        probe[-2] = probe[-1]
        finite = probe[3:]
        median = np.median(finite)
        expected = (finite.size, finite.min(), finite.max(), 2, median, 1.4826 * np.median(np.abs(finite - median)))
        if np.asarray(measure(probe)).tobytes() == np.asarray(expected).tobytes():
            #verify ties, nonfinite values and payloads
            probe = np.array([0., -0., np.inf, np.nan, -np.inf, 1., 2., 2., float.fromhex("0x1p-1074")])
            indices = above(probe, 0.)
            probe.view(np.uint64)[3] = 0x7ff0000000000001
            if np.array_equal(indices, [5, 6, 7, 8]) and above(probe, 0.) is None:
                return measure, above
            return measure, None
    except Exception:
        pass  #keep the numpy implementation
    return None


def _supported(data):
    return (sys.platform == "emscripten" and data.dtype == np.float64 and data.ndim == 2
            and data.flags.c_contiguous and 1048576 <= data.size <= 4096 * 4112)


def frame_statistics(data):
    if not _supported(data):
        return None
    kernels = _verified_kernel()
    if kernels is not None:
        measure, _ = kernels
        try:
            return measure(data.ravel())
        except Exception:
            pass  #optional acceleration never blocks review
    return None


def bright_indices(data, threshold):
    """exact sparse candidates inside the three pixel margin"""
    if not _supported(data) or type(threshold) not in (float, np.float64) or not math.isfinite(threshold):
        return None
    kernels = _verified_kernel()
    if kernels is None or kernels[1] is None:
        return None
    _, above = kernels
    try:
        positions = above(data.ravel(), float(threshold))
        if positions is not None:
            height, width = data.shape
            y, x = np.divmod(positions.astype(np.intp, copy=False), width)
            interior = (y >= 3) & (y < height-3) & (x >= 3) & (x < width-3)
            return y[interior]-3, x[interior]-3
    except Exception:
        pass  #preserve the existing numpy checks
    return None
