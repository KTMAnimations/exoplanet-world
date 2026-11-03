"""16-bit display steps for a frame sequence, in the field viewer's format.

0 marks no data; 1..65535 spans the frame's finite range, top row first. The
browser builds the histogram and applies black and white cutoffs itself, so a
candidate or Rubin sequence gets the same controls as a blinked field.
"""
import gzip
import os
import tempfile
from pathlib import Path

import numpy as np

# 1: one stretch over the frames' raw counts. 2: each frame's sky removed first.
DISPLAY = 2


def sky_level(display):
    """Median of a frame's finite pixels after clipping stars at 3 robust sigma."""
    values = np.asarray(display, dtype=float)
    values = values[np.isfinite(values)]
    if not len(values):
        return 0.0
    level = float(np.median(values))
    for _ in range(5):
        spread = 1.4826 * float(np.median(np.abs(values - level)))
        kept = values[np.abs(values - level) <= 3 * spread] if spread > 0 else values
        if not len(kept) or len(kept) == len(values):
            break
        values, level = kept, float(np.median(kept))
    return level


def level(displays):
    """Return each frame minus its own sky level, and those levels.

    A sequence's sky can change by more than its whole display range
    (twilight, moonlight, a different filter or exposure time), which shows
    early frames washed out and later ones black under one stretch. This is
    an offset only; the stretch stays common to every frame, so noise is never
    scaled up to look like a detection and a fading source still fades.
    """
    displays = [np.asarray(d, dtype=float) for d in displays]
    skies = [sky_level(d) for d in displays]
    return [d - sky for d, sky in zip(displays, skies)], skies


def quantize(displays, directory, skies=None):
    """Write frame-{i}.u16.gz beside the PNGs; return per-frame display metadata.

    auto_limits are shared by every frame (the sequence's 5th to 99.5th
    percentile, the same stretch the PNGs use), so the first view matches the
    rendered frames and one histogram window fits the whole sequence. Pass
    frames from level() and their skies, which are recorded per frame.
    """
    directory = Path(directory)
    stack = np.stack([np.asarray(d, dtype=float) for d in displays])
    finite = stack[np.isfinite(stack)]
    if not len(finite):
        raise ValueError('The frames contain no finite pixels')
    low, high = (float(v) for v in np.percentile(finite, [5, 99.5]))
    metadata = []
    for index, display in enumerate(stack):
        shown = np.flipud(display)
        own = shown[np.isfinite(shown)]
        minimum, maximum = (float(own.min()), float(own.max())) if len(own) else (low, high)
        if maximum <= minimum:
            maximum = minimum + 1.0
        steps = np.where(np.isfinite(shown), np.round((shown - minimum) / (maximum - minimum) * 65534) + 1, 0).astype('<u2')
        descriptor, name = tempfile.mkstemp(dir=directory, prefix='.write-')
        try:
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(gzip.compress(steps.tobytes(), 6))
            os.replace(name, directory / f'frame-{index}.u16.gz')
        finally:
            Path(name).unlink(missing_ok=True)
        metadata.append({'minimum': minimum, 'maximum': maximum, 'auto_limits': [low, high], 'mean': float(own.mean()) if len(own) else low,
                         **({'sky': float(skies[index])} if skies is not None else {})})
    return metadata
