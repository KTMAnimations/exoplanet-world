"""frame statistics for checks and display"""
from functools import cached_property

import numpy as np


def _uint16_sky(values):
    """Exact median and MAD without full floating-point images."""
    counts = np.zeros(65536, dtype=np.int64)
    for start in range(0, values.size, 262144):
        counts += np.bincount(values[start:start + 262144], minlength=counts.size)

    def median(bins):
        ranks = [(values.size - 1) // 2, values.size // 2]
        left, right = np.searchsorted(bins.cumsum(), ranks, side="right")
        return (int(left) + int(right)) / 2

    background = median(counts)
    occupied = np.flatnonzero(counts)
    #double deviations to keep half steps
    deviations = np.abs(2 * occupied - int(2 * background))
    mad = median(np.bincount(deviations, weights=counts[occupied])) / 2
    return background, 1.4826 * mad


class ImageAnalysis:
    def __init__(self, data):
        self.data = np.asarray(data)

    @cached_property
    def finite(self):
        if self.data.dtype == np.uint16:
            return self.data.ravel()
        valid = np.isfinite(self.data)
        if valid.all():
            return self.data.ravel()
        return self.data[valid]

    @cached_property
    def limits(self):
        return float(self.finite.min()), float(self.finite.max())

    @cached_property
    def sky(self):
        if self.finite.dtype == np.uint16 and self.finite.size >= 262144:
            return _uint16_sky(self.finite)
        #keep original dtype and float64 mad
        median = float(np.median(self.finite))
        deviations = np.subtract(self.finite, median, dtype=np.float64)
        np.abs(deviations, out=deviations)
        sigma = float(1.4826 * np.median(deviations, overwrite_input=True))
        return median, sigma

    @cached_property
    def display_finite(self):
        return self.finite.astype(np.float64, copy=False)

    @cached_property
    def display_sky(self):
        if self.finite.dtype == np.dtype(np.float64):
            return self.sky
        median = float(np.median(self.display_finite))
        return median, 1.4826 * float(np.median(np.abs(self.display_finite - median)))
