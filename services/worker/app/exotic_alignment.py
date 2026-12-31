"""reuse registration inputs and median windows"""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import update_wrapper
import hashlib
import os
from types import FunctionType
from weakref import ref

import numpy as np

try:
    from .alignment_reference import ReferenceAlignment
    from .alignment_sources import clear_sources
    from .soi_registration import checked_alignment
except ImportError:
    from alignment_reference import ReferenceAlignment
    from alignment_sources import clear_sources
    from soi_registration import checked_alignment


host_median = None


def _registration_plane(image):
    return (type(image) is np.ndarray and image.ndim == 2 and image.flags.c_contiguous
            and image.dtype.kind == "f" and image.itemsize in (4, 8))


def registration_reference(image):
    if not _registration_plane(image):
        return np.copy(image)
    #normalize byte order once
    reference = np.array(image, dtype=image.dtype.newbyteorder("="), copy=True)
    reference.flags.writeable = False
    return reference


class _RegistrationPair(tuple):
    @property
    def shape(self):
        return (2, *self[0].shape)


def registration_pair(images):
    image, reference = images
    if (_registration_plane(image) and _registration_plane(reference)
            and reference.flags.owndata and not reference.flags.writeable
            and reference.dtype.isnative and image.shape == reference.shape
            and image.itemsize == reference.itemsize):
        #transformation reads individual planes only
        current = np.ascontiguousarray(image, dtype=reference.dtype)
        return _RegistrationPair((current, reference))
    return np.array(images)


class _Registration:
    def __init__(self, library):
        self.library = library
        self.references = OrderedDict()

    def find_transform(self, source, target):
        return checked_alignment(self._match(source, target), source, target)

    def _match(self, source, target):
        #cache only full immutable reference views
        owner = getattr(source, "base", None)
        if (not _registration_plane(owner) or owner.flags.writeable or not owner.flags.owndata
                or type(source) is not np.ndarray or source.dtype != owner.dtype
                or source.shape != owner.shape or source.strides != owner.strides):
            return self.library.find_transform(source, target)
        key = id(owner)
        saved = self.references.get(key)
        if saved is not None and saved[0]() is owner:
            self.references.move_to_end(key)
            return saved[1].find(target)
        alignment = ReferenceAlignment(owner)
        if alignment.source is not owner:
            #retain raw and smoothed detections
            self.references[key] = ref(owner), alignment
            if len(self.references) > 2:
                self.references.popitem(last=False)
        return alignment.find(target)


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
        #results cannot be mutated by other calls
        return np.frombuffer(data, dtype=np.float64).reshape(shape).copy()
    except Exception:
        return None  #scipy selector stays available


def _compiled_median(image):
    """exact odd window selection for alignment images"""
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
        #temporary for alignment, missing samples return nan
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
        return None  #bounded numpy version stays available


class _MedianWindow:
    """stand in for 5x5 window view"""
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
    """adapt view_as_windows in transformation"""
    def __init__(self, view_as_windows, *, workers=None, cache_bytes=128 * 1024**2,
                 chunk_bytes=16 * 1024**2):
        self.view_as_windows = view_as_windows
        self.workers = max(1, min(2, os.cpu_count() or 1)) if workers is None else max(1, min(2, workers))
        self.pool = ThreadPoolExecutor(max_workers=self.workers) if self.workers > 1 else None
        self.cache = OrderedDict()
        self.reuse_reference = False
        self.cache_bytes, self.chunk_bytes = cache_bytes, chunk_bytes
        self.cached_bytes = 0

    def __call__(self, image, window_shape, step=1):
        if (isinstance(image, np.ndarray) and image.ndim == 2 and isinstance(window_shape, (tuple, list))
                and tuple(window_shape) == (5, 5) and isinstance(step, (int, np.integer)) and step == 1
                and image.dtype.kind in "fiu" and image.size >= 256 * 256):
            return _MedianWindow(self, image)
        return self.view_as_windows(image, window_shape, step=step)

    def _read(self, image, stored):
        if (self.reuse_reference and _registration_plane(image)
                and image.flags.owndata and not image.flags.writeable):
            stored.flags.writeable = False
            return stored.view()
        return stored.copy()

    def median(self, image):
        contiguous = np.ascontiguousarray(image)
        key = (image.shape, image.dtype.str,
               hashlib.sha256(memoryview(contiguous).cast("B")).digest())
        if key in self.cache:
            self.cache.move_to_end(key)
            return self._read(image, self.cache[key])
        result = _compiled_median(image)
        if result is None:
            rows = image.shape[0] - 4
            per_row = (image.shape[1] - 4) * 25 * image.dtype.itemsize
            chunk_rows = min(128, max(1, self.chunk_bytes // per_row))
            starts = range(0, rows, chunk_rows)

            def calculate(start):
                #chunk windows match full view pixels
                windows = self.view_as_windows(image[start:start + chunk_rows + 4], (5, 5), step=1)
                return np.median(windows, axis=(2, 3))

            chunks = self.pool.map(calculate, starts) if self.pool else map(calculate, starts)
            result = np.concatenate(list(chunks), axis=0)
        if result.nbytes <= self.cache_bytes:
            while self.cache and (self.cached_bytes + result.nbytes > self.cache_bytes or len(self.cache) >= 2):
                _, previous = self.cache.popitem(last=False)
                self.cached_bytes -= previous.nbytes
            self.cache[key] = result
            self.cached_bytes += result.nbytes
            return self._read(image, result)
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
            pass  #optional memory cleanup, output unchanged


@contextmanager
def accelerated_alignment(namespace, *, workers=None):
    original = namespace.get("transformation")
    view = getattr(original, "__globals__", {}).get("view_as_windows")
    if not isinstance(original, FunctionType) or view is None:
        yield
        return
    adapter = AlignmentMedian(view, workers=workers)
    #scoped window adapter for one upstream function
    globals_ = {**original.__globals__, "view_as_windows": adapter}
    library = globals_.get("aa")
    if getattr(library, "__name__", None) == "astroalign" and getattr(library, "__version__", None) == "2.6.2":
        globals_["aa"] = _Registration(library)
        adapter.reuse_reference = True
    patched = FunctionType(original.__code__, globals_, original.__name__,
                           original.__defaults__, original.__closure__)
    patched.__kwdefaults__ = original.__kwdefaults__
    update_wrapper(patched, original)
    namespace["transformation"] = patched
    try:
        yield
    finally:
        namespace["transformation"] = original
        clear_sources()
        adapter.close()
