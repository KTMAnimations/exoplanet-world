"""reuse identical transit models in fitting"""
from collections import OrderedDict
from contextlib import contextmanager
import struct
import warnings

import numpy as np

try:
    from .exotic_claret import accelerated_transit
except ImportError:
    from exotic_claret import accelerated_transit


PARAMETERS = ('u0', 'u1', 'u2', 'u3', 'rprs', 'per', 'ars', 'ecc', 'inc', 'omega', 'tmid')


class ExactTransitModels:
    def __init__(self, original, *, max_entries=64, max_bytes=8 * 1024**2):
        self.original = original
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self.cache = OrderedDict()
        self.bytes = self.hits = self.misses = 0

    def __call__(self, times, values):
        #other dtypes run upstream, no reuse
        parameters = [values[name] for name in PARAMETERS]
        if (type(times) is not np.ndarray or times.ndim != 1 or times.dtype != np.dtype('float64')
                or any(type(value) not in (float, np.float64) for value in parameters)):
            return self.original(times, values)
        key = (times.tobytes(), struct.pack('=11d', *parameters),
               tuple(np.geterr().items()), tuple(warnings.filters))
        if key in self.cache:
            self.hits += 1
            self.cache.move_to_end(key)
            #exotic multiplies array by airmass model
            return self.cache[key].copy()
        self.misses += 1
        emitted = False
        previous = warnings.showwarning

        def showwarning(*args, **kwargs):
            nonlocal emitted
            emitted = True
            return previous(*args, **kwargs)

        warnings.showwarning = showwarning
        try:
            result = self.original(times, values)
        finally:
            warnings.showwarning = previous
        size = len(key[0]) + len(key[1]) + result.nbytes
        if not emitted and np.isfinite(result).all() and size <= self.max_bytes:
            self.cache[key] = result.copy()
            self.bytes += size
            while len(self.cache) > self.max_entries or self.bytes > self.max_bytes:
                removed, array = self.cache.popitem(last=False)
                self.bytes -= len(removed[0]) + len(removed[1]) + array.nbytes
        return result


@contextmanager
def cached_transit_models():
    from exotic.api import elca
    original = elca.transit
    cached = ExactTransitModels(accelerated_transit(original))
    elca.transit = cached
    try:
        yield cached
    finally:
        elca.transit = original
