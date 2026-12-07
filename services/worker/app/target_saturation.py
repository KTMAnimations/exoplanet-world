"""Explain a reduction with no usable fit when LCO flags the target as saturated.

This reads LCO's own bad-pixel masks at the selected target after EXOTIC has
already failed. It never changes EXOTIC's inputs, measurements or verdict.
"""
import json
from pathlib import Path

import numpy as np
from astropy.io import fits

SAMPLED_FRAMES = 12
# The telescope guides, but the star still wanders a few pixels over a night.
SEARCH_RADIUS = 8
SATURATED = 2


def saturated_target_frames(root: Path) -> tuple[int, int] | None:
    """(frames whose mask flags saturation at the target, frames checked), or None when this cannot be checked."""
    try:
        root = Path(root)
        files = json.loads((root / "science-input" / "lco-inputs.json").read_text())["files"]
        target = json.loads((root / "inits.json").read_text())["user_info"]["Target Star X & Y Pixel"]
        x, y = (int(round(float(value))) for value in target)
        names = sorted(files)
        picked = [names[index] for index in sorted(set(np.linspace(0, len(names) - 1, min(len(names), SAMPLED_FRAMES)).astype(int)))]
        flagged = checked = 0
        for name in picked:
            relative = Path(files[name]["source"])
            source = root / relative
            if relative.is_absolute() or ".." in relative.parts or not source.is_file():
                continue
            with fits.open(source, memmap=False) as hdus:
                if "BPM" not in hdus:
                    continue
                mask = hdus["BPM"]
                height, width = mask.header["NAXIS2"], mask.header["NAXIS1"]
                if not (0 <= x < width and 0 <= y < height):
                    return None
                box = mask.section[max(0, y - SEARCH_RADIUS):min(height, y + SEARCH_RADIUS + 1),
                                   max(0, x - SEARCH_RADIUS):min(width, x + SEARCH_RADIUS + 1)]
                checked += 1
                flagged += bool(np.count_nonzero(np.asarray(box).astype(np.int64) & SATURATED))
        return (flagged, checked) if checked else None
    except Exception:  # A diagnosis must never replace the failure it explains.
        return None


def saturation_explanation(root: Path) -> str | None:
    result = saturated_target_frames(root)
    if not result:
        return None
    flagged, checked = result
    if flagged * 2 < checked:
        return None
    return (f"The target star is saturated: LCO flags saturated pixels at its position in {flagged} of {checked} frames checked. "
            "Its brightness cannot be measured from these exposures, so running again will not help.")
