"""Map user-selected stars onto EXOTIC's chronological starting frame."""
from pathlib import Path

import numpy as np

from .models import ReductionSelection


def inside_image(pixel, width, height) -> bool:
    x, y = pixel
    return bool(np.isfinite(pixel).all() and 0 <= x < width and 0 <= y < height)


def reduction_coordinates(dataset: Path, selection: ReductionSelection, first: dict,
                          *, registration: dict | None = None) -> tuple[list, list]:
    """Keep the target and comparisons EXOTIC can initialize on its first frame.

    A comparison outside that frame is not a reason to discard the observation
    when other selected comparisons remain. Never substitute or clamp a target.
    """
    coordinates = np.asarray([selection.target, *selection.comparisons], dtype=float)
    if selection.reference_frame != first["path"]:
        import astroalign
        try:
            from .color_camera import read_identification_image
            source = read_identification_image(dataset / selection.reference_frame)[0]
            destination = read_identification_image(dataset / first["path"])[0]
            transform, _ = astroalign.find_transform(source, destination)
            coordinates = np.asarray(transform(coordinates), dtype=float)
        except Exception as exc:
            raise ValueError("Could not align the star-selection frame with the earliest retained frame. Choose another frame or exclude the earliest frame.") from exc
        width, height = first["width"], first["height"]
        if not inside_image(coordinates[0], width, height):
            raise ValueError("The target star is outside the earliest retained frame. Choose a target visible in both frames or exclude that frame.")
        retained = [i for i, pixel in enumerate(coordinates[1:]) if inside_image(pixel, width, height)]
    else:
        retained = list(range(len(selection.comparisons)))
    if not retained:
        raise ValueError("No selected comparison star is visible in the earliest retained frame. Select a comparison visible there or exclude that frame.")
    target = coordinates[0].tolist()
    comparisons = coordinates[1:][retained].tolist()
    if registration is not None:
        registration.update(first_frame=first["path"], target=target, comparisons=comparisons,
                            retained_comparison_indices=retained,
                            omitted_comparisons=[{"label": f"C{i + 1}", "reference_pixel": list(pixel),
                                                  "reason": "Outside the earliest retained frame"}
                                                 for i, pixel in enumerate(selection.comparisons) if i not in retained])
    return target, comparisons
