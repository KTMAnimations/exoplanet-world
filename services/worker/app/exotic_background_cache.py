"""Reuse exact clipped modes only inside the pinned, immutable frame trial loop."""
from collections import OrderedDict
from types import FunctionType, SimpleNamespace
import sys
import weakref

import numpy as np


class FrameBackground:
    """The upstream background body, with a bounded mode cache for one frame.

    Its rounded boxes repeat across aperture/annulus trials. For each box, save
    only the values where the sorted histogram reaches a new highest count.
    An upper clipping threshold then selects the same first maximal-count value
    as scipy.stats.mode; ties retain the smallest value. Flux, percentiles and
    annulus masks are evaluated on every trial. Optional bounded sorted copies
    reuse only pixel ordering in this immutable frame. A separately guarded
    option can omit background scatter only when the pinned caller discards it.

    This is enabled only for calls from the supplied EXOTIC entry's code object:
    that pinned loop does not mutate imageData during its aperture trials.
    Other callers, including mutable-image consumers, use the original body.
    """
    def __init__(self, original, caller_code, *, discard_scatter=False, reuse_sorted_boxes=False):
        self.original, self.caller_code = original, caller_code
        self.mode = original.__globals__['mode']
        self.result_type = type(self.mode(np.array([1.]), nan_policy='omit', keepdims=True))
        self.data_ref = None
        self.active = False
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.scatter = None
        self.sorted_boxes = None
        if reuse_sorted_boxes:
            from .exotic_sorted_boxes import SortedBoxes
            self.sorted_boxes = SortedBoxes()
        namespace = {**original.__globals__, 'mode': self.clipped_mode}
        if discard_scatter:
            from .exotic_unused_scatter import UnusedScatter
            self.scatter = UnusedScatter(self)
            namespace['np'] = SimpleNamespace(**{**vars(np), 'nanstd': self.scatter})
        self.kernel = FunctionType(original.__code__, namespace,
                                   original.__name__, original.__defaults__, original.__closure__)
        self.kernel.__kwdefaults__ = original.__kwdefaults__

    def __call__(self, data, *args, **kwargs):
        # entry -> aperPhot -> this adapter. The guard excludes all other uses
        # even if they happen to share the same image object or coordinates.
        caller = sys._getframe(1).f_back
        if caller is None or caller.f_code is not self.caller_code:
            return self.original(data, *args, **kwargs)
        if self.data_ref is None or self.data_ref() is not data:
            self.data_ref = weakref.ref(data)
            self.cache.clear()
            self.cache_bytes = 0
            if self.sorted_boxes is not None:
                self.sorted_boxes.clear()
            if self.scatter is not None:
                self.scatter.prepare(data)
        self.active = True
        try:
            return self.kernel(data, *args, **kwargs)
        finally:
            self.active = False

    def clipped_mode(self, values, *args, **kwargs):
        frame = sys._getframe(1)
        if (not self.active or frame.f_code is not self.original.__code__ or args
                or kwargs != {'nan_policy': 'omit', 'keepdims': True}
                or not isinstance(values, np.ndarray) or values.ndim != 1
                or values.dtype != np.dtype('float64') or frame.f_locals.get('debug')):
            return self.mode(values, *args, **kwargs)
        local = frame.f_locals
        xv, yv = local['xv'], local['yv']
        if not xv.size or xv.ndim != 2 or yv.shape != xv.shape:
            return self.mode(values, *args, **kwargs)
        key = (int(xv[0, 0]), int(xv[0, -1]), int(yv[0, 0]), int(yv[-1, 0]), xv.shape)
        if key not in self.cache:
            # These are the same unmodified detector values converted to float
            # by skybg_phot before upper clipping. Only bounded box copies can
            # outlive this call; the complete detector array is never retained.
            raw = self.sorted_boxes.get(local) if self.sorted_boxes is not None else None
            ordered = raw is not None
            if raw is None:
                raw = np.asarray(local['data'][yv, xv], dtype=float).ravel()
                raw = raw[~np.isnan(raw)]
            records = None
            # Quicksort can choose a different signed zero representative when
            # clipping changes array length. Preserve that edge case upstream.
            if raw.size and not np.any(raw == 0):
                if ordered:
                    from .exotic_sorted_boxes import sorted_unique
                    distinct, counts = sorted_unique(raw)
                else:
                    distinct, counts = np.unique(raw, return_counts=True)
                maxima = np.maximum.accumulate(counts)
                improved = np.r_[True, maxima[1:] > maxima[:-1]]
                records = (distinct[improved], counts[improved])
            size = 0 if records is None else sum(array.nbytes for array in records)
            if size > 4 * 1024**2:
                return self.mode(values, *args, **kwargs)
            while self.cache and (len(self.cache) >= 1024 or self.cache_bytes + size > 4 * 1024**2):
                _, (_, previous_size) = self.cache.popitem(last=False)
                self.cache_bytes -= previous_size
            self.cache[key] = records, size
            self.cache_bytes += size
        self.cache.move_to_end(key)
        records, _ = self.cache[key]
        if records is None:
            return self.mode(values, *args, **kwargs)
        cutoff = local['cutoff']
        if np.isnan(cutoff):  # dat > NaN is false, so upstream removes nothing.
            index = len(records[0]) - 1
        else:
            index = int(np.searchsorted(records[0], cutoff, side='right')) - 1
        if index < 0:
            return self.mode(values, *args, **kwargs)  # Preserve empty-input warnings.
        return self.result_type(np.asarray([records[0][index]], dtype=values.dtype),
                                np.asarray([records[1][index]], dtype=records[1].dtype))
