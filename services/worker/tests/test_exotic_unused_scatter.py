import unittest
import warnings
from unittest.mock import patch

import numpy as np

from app.exotic_aperture_cache import cached_aperture_kernel
from app.exotic_unused_scatter import discards_scatter
from test_exotic_centroids import image_helpers
from test_exotic_photometry import measure_grid


class UnusedScatterTests(unittest.TestCase):
    def setUp(self):
        helpers, _, _ = image_helpers()
        self.original = helpers['aperPhot']
        self.cached = cached_aperture_kernel(self.original, caller_code=measure_grid.__code__)
        self.background = self.cached.__globals__['skybg_phot']
        self.assertIsNotNone(self.background.scatter, 'The exact pinned source must exercise the optimization')
        self.image = np.random.default_rng(71).normal(100, 5, (80, 90))
        self.positions = {0: (40.2, 35.1), 1: (.1, -.2), 2: (89.9, 79.9)}
        self.apers, self.annuli = np.array([1.5, 3.123, 9.]), np.array([6., 10.5, 15.])

    def signature(self, kernel, image, policy=None):
        with np.errstate(**(policy or {})), warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            try:
                result = measure_grid(kernel, image, self.positions, self.apers, self.annuli).tobytes()
            except (ValueError, FloatingPointError) as exc:
                result = (type(exc), str(exc))
        return result, [(type(item.message), str(item.message)) for item in caught]

    def test_flux_background_and_warnings_match_for_edges_masks_and_extreme_values(self):
        masked = self.image.copy(); masked[::7, ::11] = np.nan
        infinite = self.image.copy(); infinite[1, 2] = np.inf
        huge = self.image.copy(); huge[1, 2] = 1e308
        samples = [self.image, masked, infinite, huge, np.full_like(self.image, np.nan),
                   np.full_like(self.image, 1e-300), np.zeros_like(self.image)]
        for data in samples:
            for dtype in ('<f8', '>f8'):
                pixels = data.astype(dtype)
                original_bytes = pixels.tobytes()
                self.assertEqual(self.signature(self.cached, pixels), self.signature(self.original, pixels))
                self.assertEqual(pixels.tobytes(), original_bytes)
        for policy in ({'invalid': 'raise'}, {'under': 'warn'}, {'divide': 'raise'}, {'over': 'raise'}):
            for pixels in (masked.copy(), infinite.copy()):
                self.assertEqual(self.signature(self.cached, pixels, policy), self.signature(self.original, pixels, policy))

    def test_only_guarded_unused_calls_skip_the_statistic_and_each_image_refreshes_bounds(self):
        original = np.nanstd
        with patch.object(np, 'nanstd', wraps=original) as scatter:
            self.signature(self.cached, self.image)
            scatter.assert_not_called()
            # Direct consumers retain real scatter, even after a cached trial.
            self.cached(self.image, 0, 40.2, 35.1, 3., 6.)
            self.assertEqual(scatter.call_count, 1)
            scatter.reset_mock()
            unsafe = self.image.copy(); unsafe[-1, -1] = np.inf
            self.signature(self.cached, unsafe)
            self.assertGreater(scatter.call_count, 0)
            self.assertFalse(self.background.scatter.safe_source)
            scatter.reset_mock()
            self.signature(self.cached, self.image.copy())
            scatter.assert_not_called()
            self.assertTrue(self.background.scatter.safe_source)
            self.signature(self.cached, np.full_like(self.image, np.nan))
            self.assertGreater(scatter.call_count, 0, 'Preserve all-NaN warnings')

    def test_changed_or_unavailable_source_disables_the_optimization(self):
        sky = self.original.__globals__['skybg_phot']
        self.assertTrue(discards_scatter(self.original, sky))
        with patch('app.exotic_unused_scatter.inspect.getsource', return_value='def aperPhot():\n    return sigmabg\n'):
            self.assertFalse(discards_scatter(self.original, sky))
            kernel = cached_aperture_kernel(self.original, caller_code=measure_grid.__code__)
            self.assertIsNone(kernel.__globals__['skybg_phot'].scatter)
        with patch('app.exotic_unused_scatter.inspect.getsource', side_effect=OSError('Source unavailable')):
            self.assertFalse(discards_scatter(self.original, sky))

    def test_image_bounds_are_exact_at_chunk_edges_in_both_byte_orders(self):
        guard = self.background.scatter
        bound = float(2**64)
        for dtype in ('<f8', '>f8'):
            data = np.full(256 * 1024 + 7, bound, dtype=dtype)
            for index in (0, 128 * 1024 - 1, 128 * 1024, data.size - 1):
                for value in (-bound, np.nan, 0., -0.):
                    data[index] = value; guard.prepare(data)
                    self.assertTrue(guard.safe_source)
                for value in (np.nextafter(bound, np.inf), -np.nextafter(bound, np.inf), np.inf, -np.inf):
                    data[index] = value; guard.prepare(data)
                    self.assertFalse(guard.safe_source)
                data[index] = bound
            guard.prepare(data[::2])
            self.assertFalse(guard.safe_source, 'Strided arrays retain the original statistic')


if __name__ == '__main__':
    unittest.main()
