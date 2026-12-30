"""Detector limits and decoded compressed FITS pixels."""
from astropy.io import fits
import numpy as np
import pytest

from app.calibration import read_image
from app.color_camera import read_identification_image
from app.comparison_stars import candidate_identity, measure_star, saturation_limit, tracking_identity
from app.models import ComparisonSuggestionRequest


@pytest.mark.parametrize("dtype", [np.uint16, np.uint32, np.int16, np.float32])
def test_compressed_offsets_preserve_limits_and_decoded_values(tmp_path, dtype):
    data = np.arange(4096, dtype=dtype).reshape(64, 64)
    if data.dtype.kind == "u":
        data[30, 30] = np.iinfo(dtype).max
    path = tmp_path / "detector.fits.fz"
    fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(data, compression_type="RICE_1")]).writeto(path)
    with fits.open(path, memmap=False) as hdus:
        before = hdus[1].header.copy()
        expected = hdus[1].data.copy()
    original = []
    pixels, header = read_image(path, keep_uint16=True, original=original)
    identification, detector = read_identification_image(path)
    for decoded in (pixels, original[0][0], identification):
        np.testing.assert_array_equal(decoded, expected)
    for observed in (header, original[0][1], detector):
        assert saturation_limit(observed) == saturation_limit(before)
    if data.dtype.kind == "u":
        assert saturation_limit(header) == .9 * np.iinfo(dtype).max
        assert header["BZERO"] == 2 ** (header["BITPIX"] - 1)
    else:
        assert "BZERO" not in header
    #writing floats must not rescale pixels
    output = tmp_path / "calibrated.fits"
    fits.PrimaryHDU(identification, header=detector).writeto(output)
    np.testing.assert_array_equal(fits.getdata(output), expected)
    assert "BZERO" not in fits.getheader(output)


def test_unsigned_compressed_saturation_keeps_explicit_and_physical_limits(tmp_path):
    yy, xx = np.mgrid[-32:32, -32:32]
    for peak, limit, saturated in ((49631, None, False), (61000, None, True), (49631, 44000, True)):
        image = np.rint(100 + (peak - 100) * np.exp(-(xx**2 + yy**2) / 8)).astype(np.uint16)
        hdu = fits.CompImageHDU(image, compression_type="RICE_1")
        if limit:
            hdu.header["SATURATE"] = limit
        path = tmp_path / f"{peak}-{limit}.fits.fz"
        fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(path)
        pixels, header = read_image(path)
        if saturated:
            with pytest.raises(ValueError, match="saturated"):
                measure_star(pixels, 32, 32, saturation=saturation_limit(header))
        else:
            assert measure_star(pixels, 32, 32, saturation=saturation_limit(header))["peak"] == peak


def test_only_compressed_cache_keys_are_revised(tmp_path):
    for name, compressed in (("first.fits", False), ("first.fits.gz", False), ("first.fits.fz", True)):
        request = ComparisonSuggestionRequest(reference_file=name, revision="a" * 64, target=(32, 32),
                                              filter_name="I", planet_name="WASP-5 b")
        assert ("compressed_scaling" in candidate_identity(request, "digest")) == compressed
        assert ("compressed_scaling" in tracking_identity(tmp_path, name, 2048, 2028)) == compressed
