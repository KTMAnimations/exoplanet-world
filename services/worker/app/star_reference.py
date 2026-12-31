"""map chosen stars to exotic starting frame"""
from pathlib import Path

import numpy as np

from .models import ReductionSelection


def inside_image(pixel, width, height) -> bool:
    x, y = pixel
    return bool(np.isfinite(pixel).all() and 0 <= x < width and 0 <= y < height)


def reduction_coordinates(dataset: Path, selection: ReductionSelection, first: dict,
                          *, registration: dict | None = None) -> tuple[list, list]:
    """keep target and comparisons on first frame"""
    coordinates = np.asarray([selection.target, *selection.comparisons], dtype=float)
    if selection.reference_frame != first["path"]:
        import astroalign
        try:
            from .color_camera import read_identification_image
            from .soi_registration import checked_alignment, mosaic_registration
            source, reference_header = read_identification_image(dataset / selection.reference_frame)
            destination, first_header = read_identification_image(dataset / first["path"])
            recovered = mosaic_registration(source, destination, reference_header, first_header,
                                             selection.target, selection.comparisons)
            if recovered is None:
                try:
                    match = astroalign.find_transform(source, destination)
                    transform, _ = checked_alignment(match, source, destination, reference_header, first_header)
                except Exception:
                    from .rise_registration import registration as rise_registration
                    recovered = rise_registration(source, destination, reference_header, first_header,
                                                  selection.target, selection.comparisons)
                    if recovered is None:
                        raise
            if recovered is not None:
                transform, details = recovered
                if registration is not None:
                    registration.update(details)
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
