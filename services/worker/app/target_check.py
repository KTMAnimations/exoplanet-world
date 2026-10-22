"""Read the selected BANZAI target core before staging or running EXOTIC.

This is a reference-frame check, not a claim about the whole sequence. Use the
original BPM rather than comparing calibrated counts to a raw saturation limit.
The same missing 5x5 core already prevents EXOTIC's guarded Gaussian fit.
"""
from pathlib import Path

import numpy as np
from astropy.io import fits

from .lco_pixels import banzai_structure, is_banzai
from .reference_context import reference_context


def check_reference_target(dataset: Path, reference_file: str, target, revision=None):
    context = reference_context(dataset, reference_file, revision)
    result = {"reference_file": reference_file, "revision": context["revision"],
              "target": list(target), "scope": "reference", "state": "not_applicable"}
    with fits.open(dataset / reference_file) as hdus:
        if "SCI" not in hdus or not is_banzai(hdus["SCI"].header):
            return result
        image, header, _, mask = banzai_structure(hdus)
        position = np.asarray(target, dtype=float)
        if position.shape != (2,) or not np.isfinite(position).all() or not np.equal(position, np.rint(position)).all():
            raise ValueError("Select target coordinates inside the reference image.")
        x, y = position.astype(int)
        width, height = header["NAXIS1"], header["NAXIS2"]
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError("Select target coordinates inside the reference image.")
        # Do not invent an edge rejection beyond the existing centroid policy.
        if x < 2 or y < 2 or x + 2 >= width or y + 2 >= height:
            return result
        core_mask = mask.section[y-2:y+3, x-2:x+3]
        core = image.section[y-2:y+3, x-2:x+3]
        saturated = int(np.count_nonzero(core_mask & 2))
        masked = int(np.count_nonzero(core_mask))
        nonfinite = int(np.count_nonzero(~np.isfinite(core)))
    result.update(state="clear", saturated_pixels=saturated, masked_pixels=masked, nonfinite_pixels=nonfinite)
    if saturated or masked or nonfinite:
        reason = "saturated" if saturated else "masked" if masked else "nonfinite"
        description = "saturated" if saturated else "masked as invalid by LCO" if masked else "missing valid pixel values"
        result.update(state="blocked", reason=reason, message=(
            f"The target’s core is {description} in this reference frame. EXOTIC cannot measure it reliably. "
            "Choose a reference frame with a valid, unsaturated target. If the target is saturated throughout the sequence, use another observation."))
    return result


def require_reference_target(dataset, reference_file, target):
    result = check_reference_target(dataset, reference_file, target)
    if result["state"] == "blocked":
        raise ValueError(result["message"])
    return result
