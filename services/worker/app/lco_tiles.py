"""decode uniform banzai rows with astropy"""
from astropy import __version__ as astropy_version
from astropy.io import fits
import numpy as np


_verified = {}
_COLUMNS = ("COMPRESSED_DATA", "GZIP_COMPRESSED_DATA", "ZSCALE", "ZZERO")


def _layout(image):
    if (astropy_version not in ("6.0.1", "6.1.7") or type(image) is not fits.CompImageHDU
            or image._data_loaded or image._data_replaced or image._header._modified
            or image._orig_bzero != 0 or image._orig_bscale != 1 or image._orig_bitpix != -32
            or getattr(image, "_blank", None) is not None or "compressed_data" in image.__dict__):
        return None
    info = image.fileinfo()
    if not info or info["filemode"] != "readonly":
        return None
    table = image._header
    height, width = image.shape
    if not (1 <= width <= 8192 and 1 <= height <= 8192 and height * width <= 16_777_216):
        return None
    required = {"ZIMAGE": True, "ZCMPTYPE": "RICE_1", "ZBITPIX": -32, "ZNAXIS": 2,
                "ZNAXIS1": width, "ZNAXIS2": height, "ZTILE1": width, "ZTILE2": 1,
                "ZNAME1": "BLOCKSIZE", "ZVAL1": 32, "ZNAME2": "BYTEPIX", "ZVAL2": 4,
                "ZQUANTIZ": "SUBTRACTIVE_DITHER_1", "NAXIS1": 32, "NAXIS2": height,
                "TFIELDS": 4, "TFORM2": "1PB(0)", "TFORM3": "1D", "TFORM4": "1D"}
    if (any(table.get(key) != value for key, value in required.items())
            or not table["TFORM1"].startswith("1PB(") or type(table["ZDITHER0"]) is not int
            or not 1 <= table["ZDITHER0"] <= 10000 or not 0 < table["PCOUNT"] <= 96 * 1024**2
            or any(key in table for key in ("ZBLANK", "BLANK", "THEAP", "BZERO", "BSCALE"))
            or any(key.startswith(("TZERO", "TSCAL", "TNULL", "TDIM")) for key in table)):
        return None
    return height, width


def _decode(image, shape):
    from astropy.io.fits.hdu.compressed._compression import decompress_rice_1_c, unquantize_float_c
    from astropy.io.fits.hdu.compressed._tiled_compression import _check_compressed_header

    height, width = shape
    table = image._header
    _check_compressed_header(table)
    rows = image.compressed_data
    if rows.dtype.names != _COLUMNS or len(rows) != height or image._theap != 32 * height:
        return None
    #require contiguous rice tiles without gaps
    size = table["PCOUNT"]
    indices = np.asarray(rows["COMPRESSED_DATA"], dtype=np.int64)
    if indices.shape != (height, 2):
        return None
    ends = indices.sum(axis=1)
    if (np.min(indices[:, 0]) < 4 or indices[0, 1] != 0 or ends[-1] != size
            or not np.array_equal(ends[:-1], indices[1:, 1]) or np.any(rows["GZIP_COMPRESSED_DATA"])):
        return None
    scales, offsets = rows["ZSCALE"], rows["ZZERO"]
    if not (np.all(np.isfinite(scales)) and np.all(scales > 0) and np.all(np.isfinite(offsets))):
        return None
    raw = memoryview(image._get_raw_data(size, np.uint8, image._data_offset + image._theap))
    if len(raw) != size:
        return None
    #same codecs and dither sequence
    result = np.empty(shape, np.float32)
    dest = memoryview(result).cast("B")
    seed, start, stride = table["ZDITHER0"], 0, 4 * width
    for i, (end, scale, zero) in enumerate(zip(ends.tolist(), scales.tolist(), offsets.tolist(), strict=True)):
        integers = decompress_rice_1_c(raw[start:end].tobytes(), 32, 4, width)
        if len(integers) != stride:
            return None
        row = unquantize_float_c(integers, seed + i, width, scale, zero, 1, 0, 0, 0., 4)
        dest[i * stride:(i + 1) * stride] = row
        start = end
    return result


def science_pixels(image):
    """verify first frame against stock astropy"""
    try:
        shape = _layout(image)
        if shape and _verified.get(shape, True):
            decoded = _decode(image, shape)
            if decoded is not None:
                if shape in _verified:
                    return decoded
                original = image.data
                same = original.dtype == decoded.dtype and np.array_equal(original.view("u4"), decoded.view("u4"))
                if len(_verified) < 32:
                    _verified[shape] = same
                return original
    except (ImportError, AttributeError, KeyError, TypeError, ValueError, IndexError, OverflowError, OSError, RuntimeError):
        pass
    return image.data
