import io
from unittest.mock import patch
import warnings

from astropy.io import fits
from astropy.io.fits.hdu.compressed import _compression
import numpy as np
import pytest

from app import lco_pixels as pixels


def _mask(seed=10, *, rows=1, dtype=np.uint8):
    values = np.zeros((256, 384), dtype)
    values[3::30, 8] = 255
    values[8::18, 177] = 128
    values[-1, seed] = 2
    image = fits.CompImageHDU(data=values, name="BPM", compression_type="RICE_1", tile_shape=(rows, 384))
    output = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), image]).writeto(output)
    return fits.open(io.BytesIO(output.getvalue()), memmap=False)


@pytest.fixture(autouse=True)
def _fresh():
    with (patch.object(pixels, "_previous_mask", None), patch.object(pixels, "_verified_masks", {}),
          patch.object(pixels, "platform", "emscripten")):
        yield


def test_multithreaded_hosts_keep_the_normal_decoder_and_warning_filters():
    with _mask() as current, patch.object(pixels, "platform", "linux"), patch.object(pixels, "_rice_mask") as decode:
        layer = current["BPM"]
        bad, count = pixels._bad_pixels(layer, layer.shape)
        decode.assert_not_called()
        assert count > 0 and layer._data_loaded
        assert bad.tobytes() == np.flatnonzero(layer.data).tobytes()
        assert not pixels._verified_masks


def test_changed_masks_reuse_only_equal_tiles_and_preserve_every_index():
    decode = _compression.decompress_rice_1_c
    with patch.object(_compression, "decompress_rice_1_c", wraps=decode) as codec:
        for i in (10, 98, 26):
            with _mask(i) as current, _mask(i) as baseline:
                original, layer = baseline["BPM"].data, current["BPM"]
                codec.reset_mock()
                bad, count = pixels._bad_pixels(layer, layer.shape)
                assert layer._data_loaded == (i == 10)
                assert not bad.flags.writeable
                assert count == np.count_nonzero(original)
                assert bad.tobytes() == np.flatnonzero(original).tobytes()
                assert 3 <= codec.call_count < 10
    assert pixels._verified_masks == {(256, 384): True}


def test_first_probe_mismatch_keeps_stock_values_for_later_frames():
    with patch.object(pixels, "_rice_mask", return_value=np.zeros((256, 384), np.uint8)) as decode:
        for i in (10, 66):
            with _mask(i) as current:
                layer = current["BPM"]
                bad, count = pixels._bad_pixels(layer, layer.shape)
                assert layer._data_loaded and count > 0
                assert bad.tobytes() == np.flatnonzero(layer.data).tobytes()
        decode.assert_called_once()
    assert pixels._verified_masks == {(256, 384): False}


@pytest.mark.parametrize("options", [{"rows": 2}, {"dtype": np.uint16}])
def test_other_layouts_use_stock_mask(options):
    with _mask(**options) as opened:
        layer = opened["BPM"]
        bad, count = pixels._bad_pixels(layer, layer.shape)
        assert layer._data_loaded and count == np.count_nonzero(layer.data)
        positions = np.flatnonzero(bad) if bad.ndim == 2 else bad
        assert positions.tobytes() == np.flatnonzero(layer.data).tobytes()
    assert not pixels._verified_masks


def test_invalid_offsets_never_reach_codec():
    with _mask() as opened:
        layer = opened["BPM"]
        raw = bytearray(pixels._mask_bytes(layer)[1])
        info = layer.fileinfo()
        start = info["datLoc"] - info["hdrLoc"]
        raw[start + 12:start + 16] = b"\xff" * 4
        with patch.object(_compression, "decompress_rice_1_c") as decode:
            assert pixels._rice_mask(layer, layer.shape, bytes(raw)) is None
            assert pixels._rice_mask(layer, layer.shape, bytes(raw[:start])) is None
            decode.assert_not_called()


def test_failed_probe_retries_original_without_emitting_extra_warnings():
    def warn(*_args):
        warnings.warn("invalid packed table", RuntimeWarning)

    with _mask() as opened, patch.object(pixels, "_rice_mask", side_effect=warn):
        layer = opened["BPM"]
        with warnings.catch_warnings(record=True) as seen:
            bad, _ = pixels._bad_pixels(layer, layer.shape)
        assert not seen and layer._data_loaded
        assert bad.tobytes() == np.flatnonzero(layer.data).tobytes()
        assert not pixels._verified_masks


def test_mutable_or_already_decoded_tiles_do_not_use_file_cache():
    with _mask() as opened:
        layer = opened["BPM"]
        assert pixels._mask_bytes(layer) is not None
        assert layer.compressed_data is not None
        assert pixels._mask_bytes(layer) is None
        layer.data[8, 177] = 0
        bad, _ = pixels._bad_pixels(layer, layer.shape)
        assert not bad[8, 177]
