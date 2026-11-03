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


def quantize(displays, directory):
    """Write frame-{i}.u16.gz beside the PNGs; return per-frame display metadata.

    auto_limits are shared by every frame (the sequence's 5th to 99.5th
    percentile, the same stretch the PNGs use), so the first view matches the
    rendered frames and one histogram window fits the whole sequence.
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
        metadata.append({'minimum': minimum, 'maximum': maximum, 'auto_limits': [low, high], 'mean': float(own.mean()) if len(own) else low})
    return metadata
