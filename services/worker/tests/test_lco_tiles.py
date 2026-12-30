import io
from unittest.mock import patch

from astropy.io import fits
import numpy as np
import pytest

from app import lco_tiles as tiles


def packed(seed=42, dither=1, tile_rows=1, include_blank=False):
    data = np.random.default_rng(seed).normal(400., 30., (64, 128)).astype(np.float32)
    if include_blank:
        data[10, 16] = np.nan
    image = fits.CompImageHDU(data=data, name="SCI", compression_type="RICE_1", tile_shape=(tile_rows, 128),
                              quantize_level=64., quantize_method=dither, dither_seed=seed)
    output = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), image]).writeto(output)
    return output.getvalue()


def opened(data):
    return fits.open(io.BytesIO(data), memmap=False)


def test_dithered_rows_match_astropy_bit_for_bit_after_first_verification():
    with patch.object(tiles, "_verified", {}), patch.object(tiles, "_decode", wraps=tiles._decode) as decode:
        for seed in (1, 7302, 9999):
            data = packed(seed=seed)
            with opened(data) as hdus, opened(data) as stock:
                science = hdus["SCI"]
                actual = tiles.science_pixels(science)
                assert science._data_loaded == (seed == 1)
                assert actual.tobytes() == stock["SCI"].data.tobytes()
                assert tiles._verified == {(64, 128): True}
        assert decode.call_count == 3


def test_mismatched_probe_disables_optimization_and_never_returns_probe_pixels():
    with patch.object(tiles, "_verified", {}), patch.object(tiles, "_decode", return_value=np.zeros((64, 128), "f4")) as decode:
        for seed in (156, 332):
            with opened(packed(seed=seed)) as hdus:
                science = hdus["SCI"]
                assert tiles.science_pixels(science) is science.data
                assert tiles._verified == {(64, 128): False}
        assert decode.call_count == 1


@pytest.mark.parametrize("options", [{"dither": 2}, {"tile_rows": 4}, {"include_blank": True}])
def test_nonuniform_and_masked_tables_keep_native_decoding(options):
    with opened(packed(**options)) as hdus, patch.object(tiles, "_decode", side_effect=AssertionError("unexpected decoding")):
        image = hdus["SCI"]
        assert tiles.science_pixels(image) is image.data
        if "include_blank" in options:
            assert np.isnan(image.data[10, 16])


def test_changed_tables_and_unknown_versions_keep_native_behavior():
    data = packed()
    with opened(data) as hdus:
        image = hdus["SCI"]
        image._header["CUSTOM"] = 4
        assert tiles._layout(image) is None
    with opened(data) as hdus, patch.object(tiles, "astropy_version", "other"):
        assert tiles._layout(hdus["SCI"]) is None
    with opened(data) as hdus:
        image = hdus["SCI"]
        image.compressed_data["COMPRESSED_DATA"][1, 1] += 1
        assert tiles._layout(image) is None
        assert tiles._decode(image, image.shape) is None
    with opened(data) as hdus:
        image = hdus["SCI"]
        image.data[0, 0] = 7.
        assert tiles.science_pixels(image)[0, 0] == 7.
