"""Build EXOTIC's per-pixel RA/Dec grid in row bands instead of all at once.

The pinned ``get_ra_dec`` converts every pixel in one call. For a 4096x4096
frame that alone needs about 1.9 GiB, which exceeds the shared WebAssembly
engine's 2 GiB heap. Each pixel's coordinates are independent of the others,
so converting bands of rows gives the same grid with a small working set.
"""
from contextlib import contextmanager
from functools import wraps

import numpy as np

try:
    from .liverpool_metadata import nominal_liverpool_wcs
except ImportError:  # The native runner can import this module from a standalone script.
    from liverpool_metadata import nominal_liverpool_wcs

BAND_PIXELS = 2**20


def banded_grid(original, wcs):
    @wraps(original)
    def get_ra_dec(header):
        width, height = int(header["NAXIS1"]), int(header["NAXIS2"])
        if width * height <= BAND_PIXELS:
            return original(header)
        solution = wcs(header)
        columns = np.arange(width)
        ra, dec = np.empty((height, width)), np.empty((height, width))
        rows = max(1, BAND_PIXELS // width)
        for start in range(0, height, rows):
            stop = min(height, start + rows)
            x, y = np.meshgrid(columns, np.arange(start, stop))
            ra[start:stop], dec[start:stop] = solution.all_pix2world(x, y, 1)
        return [ra, dec]
    return get_ra_dec


@contextmanager
def banded_wcs_grid(namespace):
    original, wcs = namespace.get("get_ra_dec"), namespace.get("WCS")
    if not callable(original) or not callable(wcs):
        yield
        return
    namespace["get_ra_dec"] = banded_grid(original, wcs)
    try:
        yield
    finally:
        namespace["get_ra_dec"] = original


@contextmanager
def comparison_coordinates(namespace):
    original = namespace.get("save_comp_ra_dec")
    if not callable(original):
        yield
        return

    @wraps(original)
    def save_comp_ra_dec(wcs_file, ra_file, dec_file, comp_coords):
        if wcs_file and nominal_liverpool_wcs(namespace["fits"].getheader(wcs_file)):
            wcs_file = None  # EXOTIC reports just the reference pixel in this case.
        return original(wcs_file, ra_file, dec_file, comp_coords)

    namespace["save_comp_ra_dec"] = save_comp_ra_dec
    try:
        yield
    finally:
        namespace["save_comp_ra_dec"] = original
