import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.display_limits import auto_display_limits
from app.frame_checks import image_statistics
from app.image_analysis import ImageAnalysis
from app.preview import _overview_pixels, _pixel_preview


class SharedImageAnalysisTests(unittest.TestCase):
    def test_browser_statistics_admit_medium_native_planes_only(self):
        from app import frame_statistics
        with patch.object(frame_statistics, "sys", platform="emscripten"):
            for shape in ((500, 600), (480, 640), (1023, 1024)):
                plane = np.zeros(shape, dtype=np.float64)
                self.assertTrue(frame_statistics._supported(plane))
                self.assertFalse(frame_statistics._supported(plane[:, ::-1]))
                self.assertFalse(frame_statistics._supported(plane.astype("f4")))
            for shape in ((499, 600), (513, 513), (480, 640, 1)):
                self.assertFalse(frame_statistics._supported(np.empty(shape, dtype=np.float64)))
        with patch.object(frame_statistics, "sys", platform="linux"):
            self.assertFalse(frame_statistics._supported(np.empty((480, 640), dtype=np.float64)))

    def test_browser_counts_reuse_exact_sky_without_eager_finite_copy(self):
        data = np.random.default_rng(84).normal(100, 3, (128, 129))
        data[2, :3] = np.nan, np.inf, -np.inf
        data[5:10, 8:10] = 500.
        baseline = ImageAnalysis(data)
        expected = image_statistics(data, analysis=baseline)
        overview = _pixel_preview(data, fits.Header(), max_size=16, statistics=expected, analysis=baseline)
        summary = (baseline.finite.size, *baseline.limits, 10, *baseline.sky)
        analysis = ImageAnalysis(data)
        with patch("app.frame_statistics.frame_statistics", return_value=summary) as measure:
            actual = image_statistics(data, analysis=analysis)
            self.assertEqual(actual, expected)
            self.assertNotIn("finite", vars(analysis))
            self.assertEqual(_pixel_preview(data, fits.Header(), max_size=16, statistics=actual, analysis=analysis), overview)
            measure.assert_called_once_with(data)

    def test_exact_sky_even_when_regular_sampling_misses_the_median(self):
        rng = np.random.default_rng(1357)
        aliased = rng.normal(400., 2., (512, 512))
        aliased[:, ::4] = 65535.
        masked = rng.normal(-12, 15, (641, 651))
        masked[:10, ::7] = np.nan
        masked[:5, 1::7] = np.inf
        for data in (aliased, masked, rng.normal(size=(601, 601)), rng.normal(size=(512, 512)),
                     np.repeat([1., 3.], 262144).reshape(512, 1024), np.zeros((512, 512))):
            original = data.copy()
            finite = data[np.isfinite(data)]
            median = np.median(finite)
            expected = median, 1.4826 * np.median(np.abs(finite - median))
            self.assertEqual(ImageAnalysis(data).sky, expected)
            np.testing.assert_array_equal(data, original)

    def test_large_unsigned_frames_match_exact_median_and_absolute_deviation(self):
        rng = np.random.default_rng(41)
        for data in (rng.integers(0, 65536, (513, 513), dtype=np.uint16),
                     rng.integers(432, 512, (1024, 514), dtype=np.uint16)[:, ::2],
                     np.tile(np.array([0, 1, 65534, 65535], dtype=np.uint16), (512, 128)),
                     np.full((512, 512), 65535, dtype=np.uint16)):
            original = data.copy()
            background = float(np.median(data))
            noise = 1.4826 * float(np.median(np.abs(data.astype(float) - background)))
            with patch("numpy.median", side_effect=AssertionError("full image median")):
                self.assertEqual(ImageAnalysis(data).sky, (background, noise))
            np.testing.assert_array_equal(data, original)

    def test_shared_statistics_preserve_dtype_sensitive_results_and_source_pixels(self):
        for dtype in (np.float64, np.float32, np.int16):
            with self.subTest(dtype=dtype):
                data = np.random.default_rng(4).normal(100, 3, (64, 65)).astype(dtype)
                if np.issubdtype(dtype, np.floating):
                    data[0, :3] = [np.nan, np.inf, -np.inf]
                original = data.copy()
                expected = image_statistics(data), auto_display_limits(data), _pixel_preview(data, fits.Header(), max_size=16)
                analysis = ImageAnalysis(data)
                actual = image_statistics(data, analysis=analysis), auto_display_limits(data, analysis=analysis), _pixel_preview(data, fits.Header(), max_size=16, analysis=analysis)
                self.assertEqual(actual, expected)
                np.testing.assert_array_equal(data, original)

    def test_quality_and_preview_share_the_two_full_image_medians(self):
        data = np.random.default_rng(4).normal(100, 3, (64, 65))
        analysis = ImageAnalysis(data)
        with patch('numpy.median', wraps=np.median) as median:
            statistics = image_statistics(data, analysis=analysis)
            _pixel_preview(data, fits.Header(), max_size=16, statistics=statistics, analysis=analysis)
        self.assertEqual(sum(np.size(call.args[0]) == data.size for call in median.call_args_list), 2)

    def test_overviews_average_finite_pixels_at_partial_edges_and_empty_blocks(self):
        data = np.random.default_rng(4).normal(100, 3, (17, 19))
        data[:4, :4] = np.nan
        data[7, 8] = np.inf
        original = data.copy()
        for stride in (1, 4, 30):
            result = _overview_pixels(data, stride)
            if stride == 1:
                np.testing.assert_array_equal(result, data)
                continue
            for y in range(result.shape[0]):
                for x in range(result.shape[1]):
                    block = data[y*stride:(y+1)*stride, x*stride:(x+1)*stride]
                    finite = block[np.isfinite(block)]
                    if finite.size:
                        self.assertAlmostEqual(result[y, x], finite.mean(), places=12)
                    else:
                        self.assertTrue(np.isnan(result[y, x]))
        np.testing.assert_array_equal(data, original)
