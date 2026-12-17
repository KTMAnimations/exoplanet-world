"""Run EXOTIC's actual reference-target initialization as an advisory.

Production callers execute this in the shared WASM reduction runtime. BANZAI
pixels are decoded with the same mask reader used by EXOTIC's science inputs.
The pinned fitting bodies and initialization decision are shared with reduction;
mask counts only explain failures and never supply a separate quality threshold.
"""
from pathlib import Path
import sys

import numpy as np
from astropy.io import fits

from .lco_pixels import banzai_pixels, banzai_structure, is_banzai
from .reference_context import reference_context
from .exotic_centroids import reference_target_fitter, initial_target_measurement, target_measurement_available


SAMPLED_FRAMES = 12
SATURATED = 2


def sampled_target_frames(dataset: Path, files, reference_file: str, target) -> list[dict]:
    """LCO's own flags at the target in frames spread across the observation.

    The reference check covers one frame. A star that saturates when the seeing
    sharpens is unmeasurable in the other frames, which leaves a light curve
    with few points. Each frame's own astrometric solution places the target,
    so drift between frames is followed. Frames without a solution, or with the
    target off the detector, are left out. This reads masks only and never
    changes a pixel or decides what EXOTIC measures.
    """
    import warnings
    from astropy.wcs import WCS

    def solution(header):
        if str(header.get("WCSERR", 0)).strip() not in {"0", "0.0"}:
            return None  # BANZAI records a failed solution here.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            wcs = WCS(header)
        return wcs if wcs.has_celestial else None

    try:
        with fits.open(dataset / reference_file, memmap=False) as hdus:
            reference = solution(hdus["SCI"].header)
        if reference is None:
            return []
        sky = [float(value) for value in reference.pixel_to_world_values(float(target[0]), float(target[1]))]
        if not np.isfinite(sky).all():
            return []
    except Exception:
        return []
    names = [name for name in files if name != reference_file and not Path(name).is_absolute() and ".." not in Path(name).parts]
    picked = [names[index] for index in sorted(set(np.linspace(0, len(names) - 1, min(len(names), SAMPLED_FRAMES)).astype(int)))] if names else []
    frames = []
    for name in picked:
        try:
            with fits.open(dataset / name, memmap=False) as hdus:
                if "SCI" not in hdus or "BPM" not in hdus or not is_banzai(hdus["SCI"].header):
                    continue
                header = hdus["SCI"].header
                wcs = solution(header)
                if wcs is None:
                    continue
                position = [float(value) for value in wcs.world_to_pixel_values(*sky)]
                if not np.isfinite(position).all():
                    continue
                x, y = (int(round(value)) for value in position)
                if not (2 <= x < header["NAXIS1"] - 2 and 2 <= y < header["NAXIS2"] - 2):
                    continue
                core = np.asarray(hdus["BPM"].section[y-2:y+3, x-2:x+3]).astype(np.int64)
                frames.append({"file": name, "saturated": bool(np.count_nonzero(core & SATURATED)), "masked": bool(np.count_nonzero(core))})
        except Exception:
            continue  # The frame review reports unreadable frames.
    return frames


def check_reference_target(dataset: Path, reference_file: str, target, revision=None):
    context = reference_context(dataset, reference_file, revision)
    result = {"reference_file": reference_file, "revision": context["revision"],
              "target": list(target), "scope": "reference", "blocking": False, "state": "not_applicable"}
    with fits.open(dataset / reference_file, memmap=False) as hdus:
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
        from .color_camera import bayer_pattern
        if bayer_pattern(header):
            # This advisory currently covers monochrome BANZAI inputs only.
            # Do not substitute an image-processing approximation for EXOTIC.
            return result
        core_mask = mask.section[max(0, y-2):y+3, max(0, x-2):x+3]
        core = image.section[max(0, y-2):y+3, max(0, x-2):x+3]
        saturated = int(np.count_nonzero(core_mask & 2))
        masked = int(np.count_nonzero(core_mask))
        nonfinite = int(np.count_nonzero(~np.isfinite(core)))
        pixels, _, _, _ = banzai_pixels(hdus)
    fitter = reference_target_fitter(reference_file)
    parameters = initial_target_measurement(fitter, pixels, position)
    available = target_measurement_available(parameters)
    result.update(state="clear", saturated_pixels=saturated, masked_pixels=masked, nonfinite_pixels=nonfinite)
    result["frames"] = sampled_target_frames(dataset, context["files"], reference_file, target)
    result["measurement"] = {"method": "EXOTIC fit_centroid", "available": available,
                             "runtime": "wasm" if sys.platform == "emscripten" else "native",
                             "parameters": [float(value) if np.isfinite(value) else None for value in parameters]}
    if available:
        result["message"] = "EXOTIC can initialize the target on this reference frame."
    if not available:
        reason = "saturated" if saturated else "masked" if masked else "nonfinite" if nonfinite else "fit"
        explanation = (f" LCO flags {saturated} saturated core pixel{'s' if saturated != 1 else ''}." if saturated else
                       " LCO flags invalid pixels in the target’s core." if masked else
                       " The target’s core contains missing pixel values." if nonfinite else "")
        result.update(state="warning", reason=reason, message=(
            f"EXOTIC could not initialize the target on this reference frame.{explanation} "
            "You can still run the reduction; other retained frames may be usable."))
    return result
