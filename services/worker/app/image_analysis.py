"""frame statistics for checks and display"""
from functools import cached_property

import numpy as np


def image_too_large(width, height, *, header=None, reference_file=None):
    """permit only verified unbinned liverpool geometry"""
    if width * height <= 16_777_216:
        return False
    if (width, height) != (4096, 4112):
        return True
    if header is None:
        #browser solve strips all original headers
        from .archive_providers import filename_pattern
        name = (reference_file or "").rsplit("/", 1)[-1]
        return not (reference_file == f"science/{name}" and name.startswith("h_e_")
                    and filename_pattern("liverpool").fullmatch(name))
    if (header.get("NAXIS1"), header.get("NAXIS2")) != (width, height):
        return True
    from .liverpool_metadata import validate_header
    try:
        validate_header(header)
    except (ValueError, TypeError, KeyError):
        return True
    return False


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


def _median(values, *, overwrite_input=False):
    """narrow the search, verify both exact ranks"""
    size = values.size
    if size >= 262144 and values.dtype == np.float64:
        sample = values[::size // 65536]
        ranks = [int(sample.size * p) for p in (.49, .51)]
        low, high = np.partition(sample, ranks)[ranks]
        left, right = (size - 1) // 2, size // 2
        selected = values < low
        below = np.count_nonzero(selected)
        if below <= left:
            np.logical_not(selected, out=selected)
            selected &= values <= high
            count = np.count_nonzero(selected)
            #sample only guides the search
            if below + count > right and count < size // 3:
                middle = values[selected]
                middle.partition([left - below, right - below])
                return np.mean(middle[left - below:right - below + 1])
    return np.median(values, overwrite_input=overwrite_input)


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
    def counts(self):
        """finite pixels and observed maximum count"""
        if "finite" not in self.__dict__:
            from .frame_statistics import frame_statistics
            summary = frame_statistics(self.data)
            if summary is not None:
                count, low, high, peaks, median, sigma = summary
                self.limits = (low, high)
                self.sky = (median, sigma)
                return count, peaks
        finite = self.finite
        return finite.size, int(np.count_nonzero(finite == self.limits[1])) if finite.size else 0

    @cached_property
    def limits(self):
        return float(self.finite.min()), float(self.finite.max())

    @cached_property
    def sky(self):
        if self.finite.dtype == np.uint16 and self.finite.size >= 262144:
            return _uint16_sky(self.finite)
        #keep original dtype and float64 mad
        median = float(_median(self.finite))
        deviations = np.subtract(self.finite, median, dtype=np.float64)
        np.abs(deviations, out=deviations)
        sigma = float(1.4826 * _median(deviations, overwrite_input=True))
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
