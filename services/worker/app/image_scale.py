"""Read angular pixel scale from observation headers without inventing a value."""
import numpy as np
from astropy.wcs import WCS
from astropy.wcs.utils import proj_plane_pixel_scales


def image_scale(header):
    for key in ('IM_SCALE', 'PIXSCALE', 'SECPIX'):
        try:
            if isinstance(header[key], (bool, np.bool_)):
                continue
            value = float(header[key])
            if np.isfinite(value) and 0 < value < 1000:
                return value
        except (KeyError, TypeError, ValueError):
            pass
    try:
        wcs = WCS(header).celestial
        values = np.asarray(proj_plane_pixel_scales(wcs)) * 3600
        if wcs.has_celestial and values.size == 2 and np.isfinite(values).all() and (values > 0).all() and (values < 1000).all():
            return float(np.mean(values))
    except (ValueError, TypeError):
        pass
    return None
