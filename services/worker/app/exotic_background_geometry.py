"""Bounded copies of the pinned background grid and its exact radial distances."""
import ast
from collections import OrderedDict
import hashlib
import inspect

import numpy as np


def verified_geometry(mesh):
    try:
        if mesh.__globals__.get('np') is not np:
            return None
        tree = ast.parse(inspect.getsource(mesh))
        for node in ast.walk(tree):
            if getattr(node, 'type_params', None) == []:
                del node.type_params
        checksum = hashlib.sha256(ast.dump(tree, include_attributes=False).encode()).hexdigest()
        if checksum != '9e66a52f6355c2433e4be8b4b77f2c19d687e4b0e960a65cc78136aacaf9dda8':
            return None
        return BackgroundGeometry(mesh)
    except (AttributeError, OSError, TypeError, SyntaxError):
        return None


class BackgroundGeometry:
    def __init__(self, mesh):
        self.mesh = mesh
        self.cache = OrderedDict()
        self.bytes = 0
        self.unindexed = set()
        self.count_hits = 0

    def clear(self):
        self.cache.clear()
        self.bytes = 0
        self.unindexed.clear()

    def _store(self, key, entry):
        if key in self.cache:
            self.bytes -= sum(a.nbytes for a in self.cache.pop(key)[1:])
        self.unindexed.discard(key)
        self.cache[key] = entry
        self.bytes += sum(a.nbytes for a in entry[1:])
        while len(self.cache) > 16 or self.bytes > 32 * 1024**2:
            previous_key, previous = self.cache.popitem(last=False)
            self.bytes -= sum(a.nbytes for a in previous[1:])
            self.unindexed.discard(previous_key)

    def get(self, shape, xc, yc, r, dr):
        # Bounds prevent warnings from the extra pixels in the expanded grid.
        # All unsupported calls retain the original body and numerical policy.
        if (len(shape) != 2 or not all(0 < size <= 65536 for size in shape)
                or any(type(value) not in (float, np.float64) for value in (xc, yc, r, dr))
                or not np.isfinite([xc, yc, r, dr]).all()
                or not (0 <= xc < shape[1] and 0 <= yc < shape[0] and 0 <= r <= 128 and 0 < dr <= 128)
                or np.geterr() != {'divide': 'warn', 'over': 'warn', 'under': 'ignore', 'invalid': 'warn'}):
            return None
        box = np.round(r + dr)
        if box > 128:
            return None
        height, width = shape
        key = (float(xc).hex(), float(yc).hex(), height, width)
        entry = self.cache.get(key)
        if entry is None or entry[0] < box:
            capacity = 1 << max(0, (max(1, int(box)) - 1).bit_length())
            xv, yv = self.mesh([xc, yc], capacity, maxx=width, maxy=height)
            rv = ((xv - xc) ** 2 + (yv - yc) ** 2) ** 0.5
            for array in (xv, yv, rv):
                array.flags.writeable = False
            empty = np.empty(0)
            entry = (capacity, xv, yv, rv, empty, empty)
            self._store(key, entry)
        self.cache.move_to_end(key)
        capacity, xv, yv, rv = entry[:4]
        ix, iy = int(np.round(xc)), int(np.round(yc))
        x0, y0 = max(0, ix - capacity), max(0, iy - capacity)
        region = (slice(int(max(0, iy - box) - y0), int(min(height, iy + box + 1) - y0)),
                  slice(int(max(0, ix - box) - x0), int(min(width, ix + box + 1) - x0)))
        return xv[region], yv[region], rv[region]

    def annulus_count(self, shape, xc, yc, r, dr):
        """Count the strict annulus after a successful get with these arguments.

        Use the original, already evaluated distances, not an analytic area or
        rearranged distance formula. An exact lower bound on excluded grid
        points proves that searching the expanded grid counts only points in
        the original rounded box. Inconclusive bounds retain the original mask.
        """
        key = (float(xc).hex(), float(yc).hex(), *shape)
        entry = self.cache.get(key)
        if entry is None or key in self.unindexed:
            return None
        capacity, xv, yv, rv, ordered, outside = entry
        if not ordered.size:
            try:
                ix, iy = int(np.round(xc)), int(np.round(yc))
                ring = np.maximum(np.abs(xv - ix), np.abs(yv - iy))
                minima = np.full(capacity + 2, np.inf)
                np.minimum.at(minima, ring.ravel(), rv.ravel())
                outside = np.minimum.accumulate(minima[::-1])[::-1]
                ordered = np.sort(rv.ravel())
                for array in (ordered, outside):
                    array.flags.writeable = False
            except MemoryError:
                # Optional indexing must not fail a run or retry an allocation
                # on every trial. Growth, eviction and frame changes reset it.
                self.unindexed.add(key)
                return None
            self._store(key, (capacity, xv, yv, rv, ordered, outside))
        outer = r + dr
        box = int(np.round(outer))
        if box > capacity or outer > outside[box + 1]:
            return None
        self.count_hits += 1
        return np.intp(max(0, int(np.searchsorted(ordered, outer, side='left'))
                          - int(np.searchsorted(ordered, r, side='right'))))
