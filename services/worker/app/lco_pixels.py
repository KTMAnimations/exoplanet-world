"""Exact, frame-at-a-time BANZAI pixels shared by review and the EXOTIC child."""
import numpy as np


def is_banzai(header):
    return str(header.get("ORIGIN", "")).upper() == "LCOGT" and header.get("RLEVEL") == 91


def banzai_structure(hdus):
    """Check required science/mask structure without decoding image arrays."""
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
    data = None if metadata_only else np.array(image.data, dtype=np.float64)
    values = mask.data
    if values is None or values.shape != shape:
        raise ValueError("LCO’s bad-pixel mask does not match the science image.")
    bad = values != 0
    masked = int(np.count_nonzero(bad))
    if data is not None:
        data[bad] = np.nan
    return data, header, steps, masked
