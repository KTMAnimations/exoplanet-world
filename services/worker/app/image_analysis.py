"""frame statistics for checks and display"""
from functools import cached_property

import numpy as np


class ImageAnalysis:
    def __init__(self, data):
        self.data = np.asarray(data)

    @cached_property
    def finite(self):
        return self.data[np.isfinite(self.data)]

    @cached_property
    def limits(self):
        return float(self.finite.min()), float(self.finite.max())

    @cached_property
    def sky(self):
        #keep original dtype and float64 mad
        median = float(np.median(self.finite))
        sigma = float(1.4826 * np.median(np.abs(self.finite.astype(float, copy=False) - median)))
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
