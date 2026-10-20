"""Green-channel identification previews; EXOTIC demosaics science itself.

Use EXOTIC's bilinear library and full image geometry. Uploaded mosaics remain
unchanged; shared CCDProc calibration of staged mosaics precedes green extraction.
"""
import hashlib
import json
from uuid import uuid4

import numpy as np
from astropy.io import fits


def bayer_pattern(header):
    pattern = str(header.get("BAYERPAT", "")).strip().upper()
    if not pattern:
        return None
    if pattern not in {"RGGB", "BGGR", "GRBG", "GBRG"}:
        raise ValueError("Unsupported BAYERPAT. Prepare this color image outside the site first")
    try:
        dx, dy = int(header.get("XBAYROFF", 0)), int(header.get("YBAYROFF", 0))
    except (TypeError, ValueError):
        raise ValueError("Invalid Bayer pixel offsets") from None
    tile = np.array(list(pattern)).reshape(2, 2)
    return "".join(np.roll(tile, (-dy % 2, -dx % 2), axis=(0, 1)).ravel())


def identification_pixels(data, header):
    pattern = bayer_pattern(header)
    if pattern is None:
        return data
    from colour_demosaicing import demosaicing_CFA_Bayer_bilinear
    # Do not quantize the derived green channel back to integer raw ADU.
    return demosaicing_CFA_Bayer_bilinear(np.asarray(data, dtype=float), pattern)[:, :, 1]


def read_identification_image(path, *, calibrated=False):
    from .calibration import read_image
    data, header = read_image(path, calibrated=calibrated)
    return identification_pixels(data, header), header


def color_review(dataset, review):
    if review.get("color_review_version") == 1:
        return review
    base = hashlib.sha256(json.dumps(review["frames"], sort_keys=True).encode()).hexdigest()
    cache = dataset.parent / "color-review.json"
    try:
        saved = json.loads(cache.read_text())
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict) or saved.get("base") != base:
        colors = {}
        for frame in review["frames"]:
            if frame.get("error"):
                continue
            try:
                with fits.open(dataset / frame["path"], memmap=False) as hdus:
                    header = next(hdu.header for hdu in hdus if hdu.header.get("NAXIS") == 2)
                    pattern = bayer_pattern(header)
                    if pattern:
                        colors[frame["path"]] = {"bayer_pattern": pattern}
            except (OSError, ValueError, StopIteration) as exc:
                colors[frame["path"]] = {"error": str(exc)}
        saved = {"base": base, "colors": colors}
        temporary = cache.with_suffix(f".{uuid4().hex}.tmp")
        temporary.write_text(json.dumps(saved))
        temporary.replace(cache)
    return {**review, "color_review_version": 1, "frames": [{**frame, **saved["colors"].get(frame["path"], {})} for frame in review["frames"]]}
