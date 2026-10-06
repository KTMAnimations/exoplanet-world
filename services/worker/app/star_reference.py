"""Map user-selected stars onto EXOTIC's chronological starting frame."""
from pathlib import Path

import numpy as np
from astropy.io import fits

from .models import ReductionSelection


def reduction_coordinates(dataset: Path, selection: ReductionSelection, first: dict) -> tuple[list, list]:
    coordinates = np.asarray([selection.target, *selection.comparisons], dtype=float)
    if selection.reference_frame != first["path"]:
        import astroalign
        try:
            source = np.asarray(fits.getdata(dataset / selection.reference_frame), dtype=float)
            destination = np.asarray(fits.getdata(dataset / first["path"]), dtype=float)
            transform, _ = astroalign.find_transform(source, destination)
            coordinates = np.asarray(transform(coordinates), dtype=float)
        except Exception as exc:
            raise ValueError("Could not align the star-selection frame with the earliest retained frame. Choose another frame or exclude the earliest frame.") from exc
        width, height = first["width"], first["height"]
        if not np.isfinite(coordinates).all() or any(x < 0 or y < 0 or x >= width or y >= height for x, y in coordinates):
            raise ValueError("Selected stars fall outside the earliest retained frame. Choose stars visible in both frames or exclude that frame.")
    return coordinates[0].tolist(), coordinates[1:].tolist()
