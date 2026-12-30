"""Checksums of bounded original FITS data blocks."""

import numpy as np


def verified_datasum(raw, layout, header):
    try:
        expected = int(header["DATASUM"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    start, span = layout["datLoc"], layout["datSpan"]
    if start < 0 or span <= 0 or span % 2880 or start + span > len(raw):
        return None
    #include padding in the fits checksum
    words = np.frombuffer(raw, dtype=">u4", offset=start, count=span // 4)
    #bounded frames cannot overflow uint64
    total = int(words.sum(dtype=np.uint64))
    while total >> 32:
        total = (total & 0xffffffff) + (total >> 32)
    return total if total == expected else None
