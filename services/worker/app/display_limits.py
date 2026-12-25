"""display levels only, photometry untouched"""
import numpy as np

from .image_analysis import ImageAnalysis


def auto_display_limits(data: np.ndarray, *, analysis=None) -> list[float]:
    """dark sky with headroom for stars"""
    analysis = analysis or ImageAnalysis(data)
    finite = analysis.display_finite
    if not finite.size:
        raise ValueError("The FITS image contains no finite pixels.")
    minimum, maximum = analysis.limits if analysis.finite.dtype == np.dtype(np.float64) else (float(finite.min()), float(finite.max()))
    if minimum == maximum:
        return [minimum, maximum]
    median, sigma = analysis.display_sky
    black = max(minimum, median - 4 * sigma)
    highlights = float(np.percentile(finite, 99.95))
    white = min(maximum, max(highlights, median + 9 * (median - black)))
    if not np.isfinite([black, white]).all() or white <= black:
        return [minimum, maximum]
    return [black, white]
