"""Bound and reuse the pinned alignment fallback's exact 5x5 median filter."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import update_wrapper
import hashlib
import os
from types import FunctionType

import numpy as np


class _MedianWindow:
    def __init__(self, owner, image, windows):
        self.owner, self.image, self.windows = owner, image, windows

    def __array_function__(self, function, types, args, kwargs):
        if function is np.median:
            if (len(args) == 1 and set(kwargs) == {"axis"}
                    and isinstance(kwargs["axis"], tuple) and kwargs["axis"] == (2, 3)):
                return self.owner.median(self.image, self.windows)
            return np.median(self.windows, *args[1:], **kwargs)
        return NotImplemented


class AlignmentMedian:
    """Adapt only view_as_windows(..., (5, 5), step=1) in transformation().

    Every window still uses numpy.median on the same ordered 25 pixels. Row
    chunks bound the partition temporary; two threads can partition independent
    chunks concurrently. A content key recognizes the unchanged reference image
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
        windows = self.view_as_windows(image, window_shape, step=step)
        if (image.ndim == 2 and isinstance(window_shape, (tuple, list))
                and tuple(window_shape) == (5, 5) and isinstance(step, (int, np.integer)) and step == 1
                and image.dtype.kind in "fiu" and image.size >= 256 * 256):
            return _MedianWindow(self, image, windows)
        return windows

    def median(self, image, windows):
        contiguous = np.ascontiguousarray(image)
        key = (image.shape, image.dtype.str,
               hashlib.sha256(memoryview(contiguous).cast("B")).digest())
        if key in self.cache:
            self.cache.move_to_end(key)
            # Source extraction may mutate its input. Keep the cached result
            # private and give the pinned function its own ordinary array.
            return self.cache[key].copy()
        rows = windows.shape[0]
        per_row = int(np.prod(windows.shape[1:])) * windows.dtype.itemsize
        chunk_rows = min(128, max(1, self.chunk_bytes // per_row))
        starts = range(0, rows, chunk_rows)

        def calculate(start):
            return np.median(windows[start:start + chunk_rows], axis=(2, 3))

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
