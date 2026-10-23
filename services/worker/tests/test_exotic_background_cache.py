"""Compare the cached statistic with SciPy, including its dtype/shape contract."""
import unittest
import warnings

import numpy as np
from scipy.stats import mode

from app.exotic_background_cache import FrameBackground


def clipped_background(data, cutoff, columns=None, debug=False):
    # The same upper-clipping operation and exact mode call as skybg_phot.
    xv, yv = np.meshgrid(np.arange(columns or data.shape[1]), np.arange(data.shape[0]))
    dat = np.array(data[yv, xv], dtype=float)
    dat[dat > cutoff] = np.nan
    return mode(dat.flatten(), nan_policy='omit', keepdims=True)


def aperture(background, data, cutoff, columns=None):
    return background(data, cutoff, columns)


def trials(background, data, cutoffs, columns=None):
    results = []
    for cutoff in cutoffs:
        results.append(aperture(background, data, cutoff, columns))
    return results


class BackgroundModeTests(unittest.TestCase):
    def assert_result(self, actual, expected):
        for value, reference in zip(actual, expected):
            self.assertEqual(value.shape, reference.shape)
            self.assertEqual(value.dtype, reference.dtype)
            self.assertEqual(value.tobytes(), reference.tobytes())

    def test_all_thresholds_match_scipy_with_ties_nonfinite_values_and_signed_zero(self):
        rng = np.random.default_rng(73)
        samples = [rng.normal(size=(30, 40)), rng.integers(-10, 20, (30, 40)).astype(float),
                   np.tile([1., 1., 2., 3., 3., 3., 4., 4., 4., 5.], (10, 1)),
                   np.full((4, 5), np.nan), np.array([[-0., 0., -0., np.inf, -np.inf, np.nan]])]
        cutoffs = [*np.linspace(-12, 22, 40), -np.inf, np.inf, np.nan]
        adapter = FrameBackground(clipped_background, trials.__code__)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            for pixels in samples:
                pixels.flat[-1] = np.nan
                for actual, expected in zip(trials(adapter, pixels, cutoffs), trials(clipped_background, pixels, cutoffs)):
                    self.assert_result(actual, expected)

    def test_cache_does_not_retain_images_or_cross_frame_boundaries(self):
        import gc
        import weakref
        adapter = FrameBackground(clipped_background, trials.__code__)
        data = np.arange(1, 51, dtype=float).reshape(5, 10)
        reference = weakref.ref(data)
        first = trials(adapter, data, [40.])[0]
        del data
        gc.collect()
        self.assertIsNone(reference())
        replacement = np.full((5, 10), 17.)
        second = trials(adapter, replacement, [40.])[0]
        self.assert_result(second, clipped_background(replacement, 40.))
        self.assertNotEqual(first.mode[0], second.mode[0])

    def test_unrecognized_callers_and_options_keep_scipy_behavior(self):
        adapter = FrameBackground(clipped_background, trials.__code__)
        pixels = np.full((5, 10), 3.)
        trials(adapter, pixels, [40.])
        pixels[:] = 19.
        self.assert_result(aperture(adapter, pixels, 40.), clipped_background(pixels, 40.))
        for kwargs in [{'axis': None}, {'nan_policy': 'propagate'}, {'keepdims': False}]:
            values = np.array([1., 1., 2.])
            self.assert_result(adapter.clipped_mode(values, **kwargs), mode(values, **kwargs))

    def test_many_boxes_evict_old_records_with_bounded_memory(self):
        adapter = FrameBackground(clipped_background, trials.__code__)
        pixels = np.random.default_rng(3).integers(1, 30, (2, 1100)).astype(float)
        for columns in range(1, 1101):
            actual = trials(adapter, pixels, [20.], columns)[0]
            self.assert_result(actual, clipped_background(pixels, 20., columns))
            self.assertLessEqual(len(adapter.cache), 1024)
            self.assertLessEqual(adapter.cache_bytes, 4 * 1024**2)
        self.assertEqual(len(adapter.cache), 1024)
