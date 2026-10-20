"""Black/white levels for display only; never modify photometry pixels."""
import numpy as np


def auto_display_limits(data: np.ndarray) -> list[float]:
    """Keep sky dark and leave headroom for stars without following hot pixels.

    Use the full image: a small regular sample can miss the bright star wings.
    Estimate the sky with the median/MAD so dark defects cannot pull black down.
    Aim for a 10% sky level on the linear display, with extra highlight headroom
    for stars. The upper percentile avoids stretching to isolated hot pixels.
    Constant images retain their true range, including truly saturated uploads.
    """
    finite = np.asarray(data, dtype=np.float64)
    finite = finite[np.isfinite(finite)]
    if not finite.size:
        raise ValueError("The FITS image contains no finite pixels.")
    minimum, maximum = float(finite.min()), float(finite.max())
    if minimum == maximum:
        return [minimum, maximum]
    median = float(np.median(finite))
    sigma = 1.4826 * float(np.median(np.abs(finite - median)))
    black = max(minimum, median - 4 * sigma)
    highlights = float(np.percentile(finite, 99.95))
    white = min(maximum, max(highlights, median + 9 * (median - black)))
    if not np.isfinite([black, white]).all() or white <= black:
        return [minimum, maximum]
    return [black, white]
