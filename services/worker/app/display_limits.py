"""Black/white levels for display only; never modify photometry pixels."""
import numpy as np


def auto_display_limits(data: np.ndarray) -> list[float]:
    """Keep sky dark and leave headroom for stars without following hot pixels.

    Use the full image: a small regular sample can miss the bright star wings.
    The median/MAD noise floor avoids amplifying quiet backgrounds excessively;
    tail percentiles retain faint detail without stretching to isolated defects.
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
    shadows, highlights = np.percentile(finite, [0.5, 99.95])
    black = max(minimum, min(float(shadows), median - 3 * sigma))
    white = min(maximum, max(float(highlights), median + 12 * sigma))
    if not np.isfinite([black, white]).all() or white <= black:
        return [minimum, maximum]
    return [black, white]
