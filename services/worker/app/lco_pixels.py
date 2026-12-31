"""frame at a time banzai pixels"""
from sys import platform
import warnings

import numpy as np

try:
    from .lco_tiles import science_pixels
except ImportError:
    from lco_tiles import science_pixels


_previous_mask = None
_verified_masks = {}


def _mask_bytes(mask):
    """match complete readonly compressed extensions"""
    from astropy.io.fits import CompImageHDU
    if type(mask) is not CompImageHDU or mask.header.get("BITPIX") != 8:
        return None
    if (getattr(mask, "_data_loaded", True) or getattr(mask, "_data_replaced", True)
            or "compressed_data" in mask.__dict__):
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


def _rice_mask(mask, shape, raw):
    from astropy import __version__ as astropy_version
    from astropy.io.fits.hdu.compressed._compression import decompress_rice_1_c
    from astropy.io.fits.hdu.compressed._tiled_compression import _check_compressed_header

    height, width = shape
    if (astropy_version not in ("6.0.1", "6.1.7") or max(shape) > 8192
            or not 65536 <= height * width <= 16_777_216
            or mask._orig_bzero != 0 or mask._orig_bscale != 1 or mask._orig_bitpix != 8
            or getattr(mask, "_blank", None) is not None):
        return
    table = mask._header
    required = {"XTENSION": "BINTABLE", "BITPIX": 8, "NAXIS": 2, "NAXIS1": 8, "NAXIS2": height,
                "GCOUNT": 1, "TFIELDS": 1, "TTYPE1": "COMPRESSED_DATA", "ZIMAGE": True, "ZBITPIX": 8,
                "ZNAXIS": 2, "ZNAXIS1": width, "ZNAXIS2": height, "ZTILE1": width, "ZTILE2": 1,
                "ZNAME1": "BLOCKSIZE", "ZVAL1": 32, "ZNAME2": "BYTEPIX", "ZVAL2": 1, "ZCMPTYPE": "RICE_1"}
    if (any(table.get(k) != v for k, v in required.items()) or not table["TFORM1"].startswith("1PB(")
            or not table["TFORM1"].endswith(")") or not table["TFORM1"][4:-1].isdigit()
            or any(key in table for key in ("BLANK", "THEAP", "BZERO", "BSCALE"))
            or any(key.startswith(("TZERO", "TSCAL", "TNULL", "TDIM")) for key in table)
            or any(key.startswith("Z") and key not in required
                   and key not in {"ZTENSION", "ZPCOUNT", "ZGCOUNT", "ZHECKSUM", "ZDATASUM"} for key in table)):
        return
    _check_compressed_header(table)
    info = mask.fileinfo()
    start = info["datLoc"] - info["hdrLoc"]
    offset = start + 8 * height
    size = table["PCOUNT"]
    if start <= 0 or not 0 < size <= len(raw) - offset:
        return
    #read complete contiguous rice descriptors
    rows = np.frombuffer(raw, ">i4", count=2 * height, offset=start).reshape(height, 2)
    ends = rows.sum(axis=1, dtype=np.int64)
    if (rows[0, 1] != 0 or np.min(rows[:, 0]) < 1 or np.max(rows[:, 0]) > int(table["TFORM1"][4:-1])
            or ends[-1] != size or not np.array_equal(ends[:-1], rows[1:, 1])):
        return
    #reuse byte identical rows within frame
    result = np.empty(shape, np.uint8)
    dest = memoryview(result).cast("B")
    saved = {}
    for i, (length, pos) in enumerate(rows.tolist()):
        tile = raw[offset + pos:offset + pos + length]
        row = saved.get(tile)
        if row is None:
            row = decompress_rice_1_c(tile, 32, 1, width)
            if len(row) != width:
                return
            if len(saved) < 128:
                saved[tile] = row
        dest[i * width:(i + 1) * width] = row
    return result


def _mask_pixels(mask, shape, key):
    #keep warning filters isolated per interpreter
    if platform != "emscripten" or key is None or not _verified_masks.get(shape, True):
        return mask.data
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            decoded = _rice_mask(mask, shape, key[1])
    except (ImportError, AttributeError, TypeError, ValueError, KeyError, IndexError, OverflowError,
            MemoryError, OSError, RuntimeError, Warning):
        decoded = None
    if decoded is None:
        return mask.data
    if shape in _verified_masks:
        return decoded
    original = mask.data
    if len(_verified_masks) < 32:
        _verified_masks[shape] = (original is not None and original.dtype == np.uint8
                                  and np.array_equal(original, decoded))
    return original


def _bad_pixels(mask, shape):
    global _previous_mask
    try:
        key = _mask_bytes(mask)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        key = None
    previous = _previous_mask
    if key is not None and previous is not None and key == previous[0] and previous[1] == shape:
        return previous[2], previous[2].size
    values = _mask_pixels(mask, shape, key)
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
