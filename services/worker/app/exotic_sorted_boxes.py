"""Reuse exact sorted detector values across overlapping background boxes."""
from collections import OrderedDict

import numpy as np


class SortedBoxes:
    """Bounded, copied values for one immutable frame in the pinned trial loop.

    Restricting an ordered sequence to a rectangle preserves its ordering. Its
    adjacent runs therefore give exactly np.unique's values and counts without
    sorting each of the star's overlapping boxes again. The mode adapter still
    handles clipping, ties, empty data and signed-zero fallback as before.
    """
    def __init__(self):
        self.cache = OrderedDict()
        self.bytes = 0

    def clear(self):
        self.cache.clear()
        self.bytes = 0

    def get(self, local):
        if not all(key in local for key in ('xc', 'yc', 'r', 'dr')):
            return None
        data, xv, yv = local['data'], local['xv'], local['yv']
        xc, yc = local['xc'], local['yc']
        box = np.round(local['r'] + local['dr'])
        if (type(data) is not np.ndarray or data.ndim != 2
                or data.dtype.kind != 'f' or data.dtype.itemsize != 8
                or not xv.size or max(data.shape) > 65536
                or not np.isfinite([xc, yc, box]).all() or not 0 <= box <= 128
                or not (0 <= xc < data.shape[1] and 0 <= yc < data.shape[0])):
            return None
        center = (int(np.round(xc)), int(np.round(yc)))
        entry = self.cache.get(center)
        if entry is None or entry[0] < box:
            capacity = 1 << max(0, (max(1, int(box)) - 1).bit_length())
            xs = np.arange(max(0, center[0] - capacity),
                           min(data.shape[1], center[0] + capacity + 1), dtype=np.int32)
            ys = np.arange(max(0, center[1] - capacity),
                           min(data.shape[0], center[1] + capacity + 1), dtype=np.int32)
            xx, yy = np.meshgrid(xs, ys)
            values = np.asarray(data[yy, xx], dtype=float).ravel()
            xx, yy = xx.ravel(), yy.ravel()
            # Integer classification avoids floating-point warnings from unusual
            # NaN payloads in the larger box, outside the current aperture.
            magnitude = values.view(np.uint64) & np.uint64(0x7fffffffffffffff)
            present = magnitude <= np.uint64(0x7ff0000000000000)
            values, xx, yy = values[present], xx[present], yy[present]
            order = np.argsort(values, kind='quicksort')
            entry = (capacity, values[order], xx[order], yy[order],
                     (xs[0], xs[-1], ys[0], ys[-1]))
            if center in self.cache:
                self.bytes -= sum(a.nbytes for a in self.cache.pop(center)[1:4])
            self.cache[center] = entry
            self.bytes += sum(a.nbytes for a in entry[1:4])
            while len(self.cache) > 16 or self.bytes > 16 * 1024**2:
                _, old = self.cache.popitem(last=False)
                self.bytes -= sum(a.nbytes for a in old[1:4])
        self.cache.move_to_end(center)
        _, values, xs, ys, bounds = entry
        x0, x1, y0, y1 = int(xv[0, 0]), int(xv[0, -1]), int(yv[0, 0]), int(yv[-1, 0])
        if not (bounds[0] <= x0 <= x1 <= bounds[1] and bounds[2] <= y0 <= y1 <= bounds[3]):
            return None
        return values[(xs >= x0) & (xs <= x1) & (ys >= y0) & (ys <= y1)]


def sorted_unique(values):
    """np.unique(..., return_counts=True) for sorted, nonempty, non-NaN data."""
    starts = np.flatnonzero(np.r_[True, values[1:] != values[:-1]])
    return values[starts], np.diff(np.r_[starts, len(values)])
