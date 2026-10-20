import base64
import tempfile
import unittest
from pathlib import Path

import numpy as np
from astropy.io import fits

from app.display_limits import auto_display_limits
from app.preview import _image_preview


class DisplayLimitsTests(unittest.TestCase):
    @staticmethod
    def star_field():
        data = np.random.default_rng(42).normal(60, 3, (400, 500))
        yy, xx = np.indices(data.shape)
        for y in (50, 150, 250, 350):
            for x in (50, 150, 250, 350, 450):
                data += 400 * np.exp(-((xx - x)**2 + (yy - y)**2) / (2 * 1.5**2))
        # Dark defects must not wash out the sky; bright ones must not hide stars.
        data[:2] -= 80
        data[0, 0] = -5000
        data[-1, -1] = 1e9
        return data

    def test_sky_stays_dark_with_headroom_for_resolved_star_profiles(self):
        data = self.star_field()
        original = data.copy()
        black, white = auto_display_limits(data)
        sky_brightness = (np.median(data) - black) / (white - black)
        self.assertGreaterEqual(sky_brightness, 0)
        self.assertLess(sky_brightness, 0.2)
        self.assertLessEqual(np.mean(data > white), 0.00051)
        self.assertLessEqual(np.mean(data < black), 0.0051)
        self.assertLess(white, 1000)  # An isolated hot pixel cannot set the white level.
        wing = data[50, 53]
        self.assertGreater((wing - black) / (white - black), sky_brightness + 0.1)
        self.assertLess(wing, white)
        np.testing.assert_array_equal(data, original)

    def test_quiet_quantized_background_has_a_noise_floor_for_display(self):
        data = np.rint(np.random.default_rng(13).normal(420, 2, (500, 650)))
        data[0, 0] = 65535
        black, white = auto_display_limits(data)
        self.assertLessEqual((420 - black) / (white - black), 0.25)
        self.assertGreater(white - 420, 15)

    def test_sparse_stars_and_dark_defects_do_not_raise_the_sky_toward_white(self):
        data = np.random.default_rng(32).normal(210, 4.5, (500, 650))
        yy, xx = np.indices(data.shape)
        for x, y in [(100, 120), (280, 300), (540, 80)]:
            data += 120 * np.exp(-((xx - x)**2 + (yy - y)**2) / (2 * 1.5**2))
        data[:, :4] -= 200  # Cold columns/flat-field shadows are not the sky.
        data[-1, -1] = 1016
        original = data.copy()
        black, white = auto_display_limits(data)
        sky = (np.median(data) - black) / (white - black)
        self.assertGreater(sky, 0.05)
        self.assertLessEqual(sky, 0.11)
        self.assertGreater(black, 180)
        self.assertLess(black, 200)
        self.assertGreater(white, 330)
        self.assertLess(white, 450)
        np.testing.assert_array_equal(data, original)

    def test_negative_calibrated_values_and_nonfinite_pixels_are_supported(self):
        data = self.star_field() - 100
        data[0, :3] = [np.nan, np.inf, -np.inf]
        black, white = auto_display_limits(data)
        self.assertTrue(np.isfinite([black, white]).all())
        self.assertLess(black, -40)
        self.assertGreater(white, -40)
        self.assertLessEqual(np.mean(data[np.isfinite(data)] > white), 0.00051)

    def test_constant_or_degenerate_images_keep_their_actual_range(self):
        self.assertEqual(auto_display_limits(np.full((50, 60), 4095)), [4095, 4095])
        self.assertEqual(auto_display_limits(np.array([np.nan, -8, -8])), [-8, -8])
        sparse = np.zeros((100, 100))
        sparse[0, 0] = 12
        self.assertEqual(auto_display_limits(sparse), [0, 12])
        with self.assertRaisesRegex(ValueError, "no finite pixels"):
            auto_display_limits(np.array([np.nan, np.inf]))

    def test_compact_and_full_previews_share_limits_without_changing_fits_pixels(self):
        data = self.star_field()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "light.fits"
            fits.writeto(path, data, fits.Header({"OBJECT": "Test b", "DARKSUB": True}))
            original = path.read_bytes()
            full = _image_preview(path)
            compact = _image_preview(path, max_size=128)
            self.assertEqual(compact["auto_limits"], full["auto_limits"])
            self.assertLess(compact["width"], full["width"])
            np.testing.assert_array_equal(np.frombuffer(base64.b64decode(full["pixels"]["data"]), dtype="<f8").reshape(data.shape), data)
            self.assertIn("DARKSUB", full["fits_header"])
            self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
