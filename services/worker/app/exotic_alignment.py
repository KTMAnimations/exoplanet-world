"""Bound and reuse the pinned alignment fallback's exact 5x5 median filter."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import update_wrapper
import hashlib
import os
from types import FunctionType

import numpy as np


host_median = None


def _host_median_result(source):
    if host_median is None:
        return None
    try:
        returned = host_median(np.ascontiguousarray(source), *source.shape)
        if returned is None:
            return None
        data = returned.to_py() if hasattr(returned, "to_py") else returned
        shape = (source.shape[0] - 4, source.shape[1] - 4)
        if memoryview(data).nbytes != shape[0] * shape[1] * 8:
            return None
        # Neither subsequent host calls nor downstream source extraction can
        # mutate another call's result or an immutable input buffer.
        return np.frombuffer(data, dtype=np.float64).reshape(shape).copy()
    except Exception:
        return None  # The independently implemented SciPy selector remains available.


def _compiled_median(image):
    """Exact odd-window selection for the pinned float64 alignment images.

    Twenty-five finite samples have one middle value, so the compiled filter
    can select that value without materializing every overlapping window.
    NumPy's one-value mean normalizes signed zero. Its NaN check propagates
    the selected NaN payload; accept only the canonical quiet NaN here and
    retain NumPy for infinities, other payloads and other representations.
    """
    if (np.__version__ != "1.26.4" or type(image) is not np.ndarray
            or image.ndim != 2 or image.dtype != np.dtype("float64")
            or min(image.shape) < 5 or image.size > 16 * 1024**2):
        return None
    try:
        bits = image.view(np.uint64)
        special = (bits & np.uint64(0x7ff0000000000000)) == np.uint64(0x7ff0000000000000)
        has_nan = bool(special.any())
        if has_nan and np.any(bits[special] != np.uint64(0x7ff8000000000000)):
            return None
        from scipy.ndimage import maximum_filter
        from scipy.signal import medfilt2d
        # This temporary is only for alignment. Any window touching a missing
        # sample becomes NaN again; no detector pixel or scientific mask changes.
        source = np.where(special, 0.0, image) if has_nan else image
        result = _host_median_result(source)
        if result is None:
            result = medfilt2d(source, kernel_size=5)[2:-2, 2:-2].copy()
        result[result == 0] = 0.0
        if has_nan:
            invalid = maximum_filter(special, size=5, mode="constant", cval=0)[2:-2, 2:-2]
            result[invalid] = np.nan
        return result
    except (ImportError, MemoryError):
        return None  # The bounded NumPy implementation remains available.


class _MedianWindow:
    """Stand in for the 5x5 window view without creating it.

    A 4096x4096 float64 image has a 3.3 GB window view. A 32-bit runtime
    cannot describe an array that large, even as a view, so the full view is
    built only for a median this adapter does not compute itself.
    """
    def __init__(self, owner, image):
        self.owner, self.image = owner, image

    def __array_function__(self, function, types, args, kwargs):
        if function is np.median:
            if (len(args) == 1 and set(kwargs) == {"axis"}
                    and isinstance(kwargs["axis"], tuple) and kwargs["axis"] == (2, 3)):
                return self.owner.median(self.image)
            windows = self.owner.view_as_windows(self.image, (5, 5), step=1)
            return np.median(windows, *args[1:], **kwargs)
        return NotImplemented


class AlignmentMedian:
    """Adapt only view_as_windows(..., (5, 5), step=1) in transformation().

    Each output is the same median of the same ordered 25 pixels. The compiled
    selector handles ordinary float64 images; bounded NumPy row chunks preserve
    all other cases. A content key recognizes the unchanged reference image
    even though EXOTIC copies it into a new two-image array for each frame.
    """
    def __init__(self, view_as_windows, *, workers=None, cache_bytes=128 * 1024**2,
                 chunk_bytes=16 * 1024**2):
        self.view_as_windows = view_as_windows
        self.workers = max(1, min(2, os.cpu_count() or 1)) if workers is None else max(1, min(2, workers))
        self.pool = ThreadPoolExecutor(max_workers=self.workers) if self.workers > 1 else None
        self.cache = OrderedDict()
        self.cache_bytes, self.chunk_bytes = cache_bytes, chunk_bytes
        self.cached_bytes = 0

    def __call__(self, image, window_shape, step=1):
        if (isinstance(image, np.ndarray) and image.ndim == 2 and isinstance(window_shape, (tuple, list))
                and tuple(window_shape) == (5, 5) and isinstance(step, (int, np.integer)) and step == 1
                and image.dtype.kind in "fiu" and image.size >= 256 * 256):
            return _MedianWindow(self, image)
        return self.view_as_windows(image, window_shape, step=step)

    def median(self, image):
        contiguous = np.ascontiguousarray(image)
        key = (image.shape, image.dtype.str,
               hashlib.sha256(memoryview(contiguous).cast("B")).digest())
        if key in self.cache:
            self.cache.move_to_end(key)
            # Source extraction may mutate its input. Keep the cached result
            # private and give the pinned function its own ordinary array.
            return self.cache[key].copy()
        result = _compiled_median(image)
        if result is None:
            rows = image.shape[0] - 4
            per_row = (image.shape[1] - 4) * 25 * image.dtype.itemsize
            chunk_rows = min(128, max(1, self.chunk_bytes // per_row))
            starts = range(0, rows, chunk_rows)

            def calculate(start):
                # Output row r reads image rows r to r + 4, so each chunk's
                # windows are the same pixels the full view would give.
                windows = self.view_as_windows(image[start:start + chunk_rows + 4], (5, 5), step=1)
                return np.median(windows, axis=(2, 3))

            chunks = self.pool.map(calculate, starts) if self.pool else map(calculate, starts)
            result = np.concatenate(list(chunks), axis=0)
        if result.nbytes <= self.cache_bytes:
            while self.cache and (self.cached_bytes + result.nbytes > self.cache_bytes or len(self.cache) >= 2):
                _, previous = self.cache.popitem(last=False)
                self.cached_bytes -= previous.nbytes
            self.cache[key] = result.copy()
            self.cached_bytes += result.nbytes
        return result

    def close(self):
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)
        self.cache.clear()
        self.cached_bytes = 0
        try:
            release = getattr(host_median, "release", None)
            if callable(release):
                release()
        except Exception:
            pass  # Optional host memory cleanup does not change scientific output.


@contextmanager
def accelerated_alignment(namespace, *, workers=None):
    original = namespace.get("transformation")
    view = getattr(original, "__globals__", {}).get("view_as_windows")
    if not isinstance(original, FunctionType) or view is None:
        yield
        return
    adapter = AlignmentMedian(view, workers=workers)
    # Give this one unchanged upstream function a scoped window adapter. Other
    # EXOTIC/NumPy functions retain their original globals and dispatch.
    globals_ = {**original.__globals__, "view_as_windows": adapter}
    patched = FunctionType(original.__code__, globals_, original.__name__,
                           original.__defaults__, original.__closure__)
    patched.__kwdefaults__ = original.__kwdefaults__
    update_wrapper(patched, original)
    namespace["transformation"] = patched
    try:
        yield
    finally:
        namespace["transformation"] = original
        adapter.close()
