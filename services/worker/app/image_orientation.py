"""Local ICRS east/north directions for the FITS viewer's right/up pixel axes."""
import warnings

import numpy as np
from astropy.wcs import FITSFixedWarning, WCS


def image_orientation(header_or_wcs, width, height):
    try:
        if isinstance(header_or_wcs, WCS):
            wcs = header_or_wcs.celestial
        else:
            if not header_or_wcs.get("CTYPE1") or not header_or_wcs.get("CTYPE2"):
                return None
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FITSFixedWarning)
                wcs = WCS(header_or_wcs).celestial
        if not wcs.has_celestial:
            return None
        x, y = (width - 1) / 2, (height - 1) / 2
        sky = wcs.pixel_to_world([x, x + 1, x], [y, y, y + 1]).icrs
        east, north = sky[0].spherical_offsets_to(sky[1:])
        matrix = np.array([east.deg, north.deg])
        scale = np.max(np.abs(matrix))
        if not np.isfinite(scale) or scale == 0:
            return None
        matrix = np.round(matrix / scale, 3)
        if abs(np.linalg.det(matrix)) < 0.01:
            return None
        return ",".join(f"{value + 0.:.3f}" for value in matrix.flat)
    except (ValueError, TypeError, AttributeError, ArithmeticError, RuntimeError):
        # Missing or unusable astrometry must never block displaying the pixels.
        return None
