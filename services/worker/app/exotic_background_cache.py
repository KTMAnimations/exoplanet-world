"""Reuse exact backgrounds only inside the pinned, immutable frame trial loop."""
from collections import OrderedDict
from types import FunctionType, SimpleNamespace
import sys
import weakref

import numpy as np

_DEFAULT_ERRORS = {"divide": "warn", "over": "warn", "under": "ignore", "invalid": "warn"}


class FrameBackground:
    """The upstream background body, with a bounded mode cache for one frame.

    Its rounded boxes repeat across aperture/annulus trials. For each box, save
    only the values where the sorted histogram reaches a new highest count.
    An upper clipping threshold then selects the same first maximal-count value
    as scipy.stats.mode; ties retain the smallest value. Flux is evaluated on
    every trial. Optional bounded sorted copies reuse only
    pixel ordering in this immutable frame. A separately guarded option omits
    discarded scatter and proves when percentile clipping cannot change the
    mode. Verified geometry can then return that mode without a clipped copy;
    inconclusive ranks retain the upstream percentile calculation. An exact
    index of those same distances can count an annulus without creating its
    mask; the original mask is still used whenever either proof needs it.

    This is enabled only for calls from the supplied EXOTIC entry's code object:
    that pinned loop does not mutate imageData during its aperture trials.
    Other callers, including mutable-image consumers, use the original body.
    """
    def __init__(self, original, caller_code, *, discard_scatter=False, reuse_sorted_boxes=False, batch_grid=False):
        self.original, self.caller_code = original, caller_code
        self.batch_grid = batch_grid
        self.grid = None
        self.mode = original.__globals__['mode']
        self.result_type = type(self.mode(np.array([1.]), nan_policy='omit', keepdims=True))
        self.data_ref = None
        self.active = False
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.scatter = None
        self.percentile = np.nanpercentile
        self.percentile_hits = 0
        self.early_hits = 0
        self.whole_box_hits = 0
        self.geometry = None
        self.prefixes = None
        self.sorted_boxes = None
        if reuse_sorted_boxes:
            from .exotic_sorted_boxes import SortedBoxes
            self.sorted_boxes = SortedBoxes()
        namespace = {**original.__globals__, 'mode': self.clipped_mode}
        if discard_scatter:
            from .exotic_unused_scatter import UnusedScatter
            from .exotic_background_geometry import verified_geometry
            self.scatter = UnusedScatter(self)
            self.geometry = verified_geometry(original.__globals__.get('mesh_box'))
            if self.geometry is not None:
                from .exotic_background_prefixes import PrefixStatistics
                self.prefixes = PrefixStatistics()
            namespace['np'] = SimpleNamespace(**{**vars(np), 'nanstd': self.scatter,
                                                'nanpercentile': self.clipped_percentile})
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
            if self.geometry is not None:
                self.geometry.clear()
            if self.prefixes is not None:
                self.prefixes.clear()
            self.grid = None
            if (self.batch_grid and self.geometry is not None and self.scatter.safe_source
                    and np.__version__ == "1.26.4" and data.ndim == 2 and max(data.shape) <= 65536
                    and np.geterr() == _DEFAULT_ERRORS):
                from .exotic_background_grid import FrameGrid
                try:
                    self.grid = FrameGrid.from_frame(self.geometry.mesh, caller.f_locals)
                except MemoryError:
                    pass  # Optional cache. Keep using the existing per-annulus calculation.
        if self.grid is not None and not kwargs and len(args) == 5 and np.geterr() == _DEFAULT_ERRORS:
            result = self.grid.get(data, *args)
            if result is not None:
                return result
        self.active = True
        try:
            retained = self.retained_mode(data, *args, **kwargs)
            if retained is not None:
                self.early_hits += 1
                self.percentile_hits += 1
                return retained
            return self.kernel(data, *args, **kwargs)
        finally:
            self.active = False

    def retained_mode(self, data, *args, **kwargs):
        # Only the verified aperPhot body calls this positional form and
        # discards scatter. Other consumers and numerical policies stay upstream.
        if (not self.active or self.geometry is None or self.scatter is None or not self.scatter.safe_source
                or kwargs or len(args) != 5 or type(data) is not np.ndarray
                or data.ndim != 2 or data.dtype.kind != 'f' or data.dtype.itemsize != 8
                or np.__version__ != '1.26.4'):
            return None
        # FITS commonly supplies big-endian float64. The pinned background
        # body converts its mode samples to native float64, as box_statistics
        # already does. The rank proof compares the same finite float64 values
        # in either byte order; the original aperture arithmetic stays intact.
        starIndex, xc, yc, r, dr = args
        geometry = self.geometry.get(data.shape, xc, yc, r, dr)
        if geometry is None:
            return None
        xv, yv, rv = geometry
        count = self.geometry.annulus_count(data.shape, xc, yc, r, dr)
        mask = None
        if count is None:
            mask = (rv > r) & (rv < (r + dr))
            count = np.sum(mask)
        if not 0 < count <= 257**2:
            return None
        # Larger boxes repeat many sorted pixels as the annulus changes. An
        # exact integer histogram of nested boxes reuses that work; small or
        # unsupported boxes keep the existing individual-box calculation.
        prefix = self.prefixes.get(self.geometry, data, xc, yc, r, dr) if self.prefixes is not None and xv.size >= 4096 else None
        if prefix is None:
            statistics = self.box_statistics(locals())
            if statistics is None:
                return None
            records, safe_max, below_count = statistics
            if records is None or safe_max is None:
                return None
            mode = records[0][-1]
        else:
            mode, _, below_count = prefix
        rank = max(0, (99 * (int(count) - 1)) // 100 - 1)
        # The annulus is a subset of this box. Its count below the proof's
        # threshold cannot exceed the cached whole-box count. A successful
        # bound therefore needs no annulus pixel copy; an inconclusive bound
        # still uses the exact annulus proof below.
        whole_box = below_count is not None and below_count <= rank
        if whole_box:
            self.whole_box_hits += 1
        if not whole_box and mask is None:
            mask = (rv > r) & (rv < (r + dr))
        if whole_box or _mode_survives_percentile(data[yv, xv][mask], mode):
            # The original cutoff retains this exact mode. Return it without
            # constructing the discarded clipped copy; aperture arithmetic,
            # annulus membership and every trial remain unchanged.
            return mode, 0., count
        return None

    def clipped_mode(self, values, *args, **kwargs):
        frame = sys._getframe(1)
        if (not self.active or frame.f_code is not self.original.__code__ or args
                or kwargs != {'nan_policy': 'omit', 'keepdims': True}
                or not isinstance(values, np.ndarray) or values.ndim != 1
                or values.dtype != np.dtype('float64') or frame.f_locals.get('debug')):
            return self.mode(values, *args, **kwargs)
        local = frame.f_locals
        box = self.box_statistics(local)
        if box is None:
            return self.mode(values, *args, **kwargs)
        records, _, _ = box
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

    def box_statistics(self, local):
        xv, yv = local['xv'], local['yv']
        if not xv.size or xv.ndim != 2 or yv.shape != xv.shape:
            return None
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
            safe_max = None
            below_count = None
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
                # Complete finite boxes within this bound make both percentile
                # interpolation and the discarded scatter free of overflows.
                if (raw.size == xv.size and -2**30 <= distinct[0]
                        and distinct[-1] <= 2**30):
                    safe_max = distinct[-1]
                    if self.geometry is not None:
                        threshold = records[0][-1] + 2**-18
                        if ordered:
                            below_count = int(np.searchsorted(raw, threshold, side='left'))
                        else:
                            index = np.searchsorted(distinct, threshold, side='left')
                            below_count = int(np.sum(counts[:index]))
            size = 0 if records is None else sum(array.nbytes for array in records)
            if size > 4 * 1024**2:
                return None
            while self.cache and (len(self.cache) >= 1024 or self.cache_bytes + size > 4 * 1024**2):
                _, (_, previous_size, _, _) = self.cache.popitem(last=False)
                self.cache_bytes -= previous_size
            self.cache[key] = records, size, safe_max, below_count
            self.cache_bytes += size
        self.cache.move_to_end(key)
        records, _, safe_max, below_count = self.cache[key]
        return records, safe_max, below_count

    def clipped_percentile(self, values, q, *args, **kwargs):
        frame = sys._getframe(1)
        if (not self.active or self.scatter is None or not self.scatter.safe_source
                or frame.f_code is not self.original.__code__ or args or kwargs
                or type(q) is not int or q != 99 or frame.f_locals.get('debug')
                or np.__version__ != '1.26.4' or type(values) is not np.ndarray
                or values.ndim != 1 or values.dtype != np.dtype('float64')
                or not 0 < values.size <= 257**2
                or np.geterr() != _DEFAULT_ERRORS):
            return self.percentile(values, q, *args, **kwargs)
        box = self.box_statistics(frame.f_locals)
        if box is not None:
            records, safe_max, _ = box
            if safe_max is not None and records is not None:
                # The final record is the full box's first maximal-count value.
                # If that mode survives upper clipping, it remains the mode.
                mode = records[0][-1]
                if _mode_survives_percentile(values, mode):
                    self.percentile_hits += 1
                    # No scientific output uses this private cutoff: the pinned
                    # aperPhot consumes only the exact mode and discards scatter.
                    # Keeping the full box gives that same mode. Empty/nonfinite
                    # boxes, signed zeros and inconclusive ranks stay upstream.
                    return np.float64(safe_max)
        return self.percentile(values, q, *args, **kwargs)


def _mode_survives_percentile(values, mode):
    """Sufficient condition only; caller checks finite bounded float64 data.

    NumPy 1.26's linear interpolation uses endpoints at the virtual 99th-
    percentile rank. This lower integer rank is conservative even when that
    virtual index rounds across an integer (at most 257**2 samples). With
    endpoints in +/-2**30, the
    absolute error of its subtraction, multiplication and addition is <2**-20.
    The 2**-18 margin also exceeds the rounding error of adding it to the mode.
    Therefore a positive decision guarantees the original cutoff retains mode.
    """
    rank = max(0, (99 * (values.size - 1)) // 100 - 1)
    return np.count_nonzero(values < mode + 2**-18) <= rank
