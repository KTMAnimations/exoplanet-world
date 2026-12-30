"""frame at a time banzai pixels"""
import numpy as np

try:
    from .lco_tiles import science_pixels
except ImportError:
    from lco_tiles import science_pixels


_previous_mask = None


def _mask_bytes(mask):
    """match complete readonly compressed extensions"""
    from astropy.io.fits import CompImageHDU
    if type(mask) is not CompImageHDU or mask.header.get("BITPIX") != 8:
        return None
    if getattr(mask, "_data_loaded", True) or getattr(mask, "_data_replaced", True):
        return None
    info = mask.fileinfo()
    if not info or info["filemode"] != "readonly":
        return None
    table = getattr(mask, "_header", None)
    if (table is None or getattr(table, "_modified", True) or table.get("ZCMPTYPE") != "RICE_1"
            or table.get("ZBITPIX") != 8 or "BZERO" in table or "BSCALE" in table or "BLANK" in table):
        return None
    start = info["hdrLoc"]
    length = info["datLoc"] + info["datSpan"] - start
    if not 0 < length <= 1024 ** 2:
        return None
    stream = info["file"]
    position = stream.tell()
    try:
        stream.seek(start)
        raw = stream.read(length)
    finally:
        stream.seek(position)
    if len(raw) == length:
        return mask.header.tostring(), bytes(raw)
    return None


def _bad_pixels(mask, shape):
    global _previous_mask
    try:
        key = _mask_bytes(mask)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        key = None
    previous = _previous_mask
    if key is not None and previous is not None and key == previous[0] and previous[1] == shape:
        return previous[2], previous[2].size
    values = mask.data
    if values is None or values.shape != shape:
        raise ValueError("LCO’s bad-pixel mask does not match the science image.")
    bad = values != 0
    count = int(np.count_nonzero(bad))
    if key is not None and count <= 262144 and values.dtype == np.uint8:
        #bound sparse indices to two mib
        indices = np.flatnonzero(bad)
        indices.flags.writeable = False
        _previous_mask = key, shape, indices
        return indices, count
    return bad, count


def is_banzai(header):
    return str(header.get("ORIGIN", "")).upper() == "LCOGT" and header.get("RLEVEL") == 91


def banzai_structure(hdus):
    """check science and mask structure only"""
    if "SCI" not in hdus:
        raise ValueError("The LCO image has no BANZAI SCI extension.")
    image = hdus["SCI"]
    header = image.header.copy()
    if not is_banzai(header) or header.get("NAXIS") != 2 or not 0 < header["NAXIS1"] * header["NAXIS2"] <= 16_777_216:
        raise ValueError("Invalid LCO BANZAI science image")
    steps = [step for step, key in (("bias", "L1IDBIAS"), ("dark", "L1IDDARK"), ("flat", "L1IDFLAT"))
             if str(header.get(key, "")).strip().upper() not in {"", "UNKNOWN", "N/A", "NONE"}]
    if not {"bias", "flat"}.issubset(steps):
        raise ValueError("The LCO image is missing its BANZAI calibration provenance.")
    shape = (header["NAXIS2"], header["NAXIS1"])
    if "BPM" not in hdus:
        raise ValueError("The LCO image is missing its BANZAI bad-pixel mask.")
    mask = hdus["BPM"]
    if (mask.header.get("NAXIS") != 2 or (mask.header.get("NAXIS2"), mask.header.get("NAXIS1")) != shape
            or mask.header.get("BITPIX") not in {8, 16, 32, 64}):
        raise ValueError("LCO’s bad-pixel mask does not match the science image.")
    if "ERR" in hdus and (hdus["ERR"].header.get("NAXIS") != 2
                         or (hdus["ERR"].header.get("NAXIS2"), hdus["ERR"].header.get("NAXIS1")) != shape):
        raise ValueError("LCO’s uncertainty map does not match the science image.")
    return image, header, steps, mask


def banzai_pixels(hdus, *, metadata_only=False):
    image, header, steps, mask = banzai_structure(hdus)
    shape = (header["NAXIS2"], header["NAXIS1"])
    data = None if metadata_only else np.array(science_pixels(image), dtype=np.float64)
    bad, masked = _bad_pixels(mask, shape)
    if data is not None:
        if bad.ndim == 1:
            data.flat[bad] = np.nan
        else:
            data[bad] = np.nan
    return data, header, steps, masked
