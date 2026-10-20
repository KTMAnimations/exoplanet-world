"""Reject non-finite centroid windows using EXOTIC's missing-measurement path.

EXOTIC 4.3.1's two least-squares attempts cannot handle NaNs. Preserve the
original pixels and finite-window fitter; a masked window is not a measurement.
"""
from functools import wraps
from pathlib import Path

import numpy as np


class NonFiniteReferenceStar(ValueError):
    """The first image cannot initialize a selected star's photometry."""


def guarded_centroid(original, mesh_box, status):
    @wraps(original)
    def fit(data, pos, starIndex, *args, **kwargs):
        # Match the upstream box argument, including its positional form.
        box = kwargs.get("box", args[1] if len(args) > 1 else 15)
        xv, yv = mesh_box(pos, box, maxx=data.shape[1], maxy=data.shape[0])
        patch = data[yv, xv]
        if patch.size and not np.isfinite(patch).all():
            name = "Target" if starIndex == 0 else f"Comparison {starIndex}"
            filename = str(status.filename)
            message = f"{name} measurement unavailable in {Path(filename).name}: masked or non-finite pixels in its centroid window."
            if status.filenameList and filename == str(status.filenameList[0]):
                raise NonFiniteReferenceStar(message + (" Exclude the earliest frame before retrying." if starIndex == 0 else " Exclude the earliest frame or replace this comparison before retrying."))
            code = "masked_target" if starIndex == 0 else f"masked_comp{starIndex}"
            if code not in status.statusByFilename.get(filename, {}):
                status._logError(code, message)
            return np.full(7, np.nan)
        return original(data, pos, starIndex, *args, **kwargs)
    return fit
