"""exact modes for nested boxes"""
from collections import OrderedDict
import numpy as np


class PrefixStatistics:
    def __init__(self):
        self.cache = OrderedDict()
        self.bytes = 0
        self.hits = 0

    def clear(self):
        self.cache.clear()
        self.bytes = 0

    def get(self, geometry, data, xc, yc, r, dr):
        #called after guards and geometry get
        key = (float(xc).hex(), float(yc).hex(), *data.shape)
        grid = geometry.cache.get(key)
        if grid is None:
            return None
        capacity, xv, yv = grid[:3]
        entry = self.cache.get(key)
        if entry is None or entry[0] != capacity:
            try:
                statistics = self.build(data, xc, yc, capacity, xv, yv)
            except MemoryError:
                statistics = None
            #cache failure so allocation is not retried
            if entry is not None:
                self.bytes -= entry[1].nbytes if entry[1] is not None else 0
            self.cache[key] = entry = (capacity, statistics)
            self.bytes += statistics.nbytes if statistics is not None else 0
            while len(self.cache) > 16 or self.bytes > 64 * 1024:
                _, previous = self.cache.popitem(last=False)
                self.bytes -= previous[1].nbytes if previous[1] is not None else 0
        self.cache.move_to_end(key)
        if entry[1] is None:
            return None
        box = int(np.round(r + dr))
        result = entry[1][box]
        if not np.isfinite(result[0]):
            return None
        self.hits += 1
        return result[0], result[1], int(result[2])

    @staticmethod
    def build(data, xc, yc, capacity, xv, yv):
        raw = data[yv, xv].ravel()
        #inspect bits before arithmetic, avoid warnings
        words = raw.view(np.dtype('u8').newbyteorder(raw.dtype.byteorder))
        magnitude = words & np.uint64(0x7fffffffffffffff)
        limit = np.float64(2**30).view(np.uint64)
        #only negative zero complicates tie breaking
        if not raw.size or not np.all((words != np.uint64(0x8000000000000000)) & (magnitude <= limit)):
            return None
        distinct, inverse = np.unique(raw, return_inverse=True)
        ix, iy = int(np.round(xc)), int(np.round(yc))
        ring = np.maximum(np.abs(xv - ix), np.abs(yv - iy)).ravel()
        inverse = inverse[np.argsort(ring)]
        ends = np.cumsum(np.bincount(ring, minlength=capacity + 1))
        counts = np.zeros(distinct.size, dtype=np.intp)
        statistics = np.full((capacity + 1, 3), np.nan)
        highest, winner, maximum, start = 0, 0, 0, 0
        for box in range(capacity + 1):
            end = ends[box]
            if end > start:
                changed, increments = np.unique(inverse[start:end], return_counts=True)
                counts[changed] += increments
                candidate = changed[np.argmax(counts[changed])]
                if counts[candidate] > highest or counts[candidate] == highest and candidate < winner:
                    winner, highest = candidate, counts[candidate]
                maximum = max(maximum, changed[-1])
            if end:
                mode = distinct[winner]
                boundary = np.searchsorted(distinct, mode + 2**-18, side='left')
                #counts fit float64, array stays small
                statistics[box] = mode, distinct[maximum], int(np.sum(counts[:boundary]))
            start = end
        statistics.flags.writeable = False
        return statistics
