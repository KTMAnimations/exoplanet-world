import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from astropy import units as u
from astropy.timeseries import BoxLeastSquares as AstropyBLS
from app.discovery import bls


class ExactBLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.env = patch.dict('os.environ', {'EXOPLANET_WORLD_WORK_ROOT': cls.temp.name})
        cls.env.start()
        bls.kernel.cache_clear()

    @classmethod
    def tearDownClass(cls):
        bls.kernel.cache_clear()
        cls.env.stop()
        cls.temp.cleanup()

    def assert_same(self, actual, expected):
        self.assertEqual(set(actual), set(expected))
        for key in expected:
            if key == 'objective':
                self.assertEqual(actual[key], expected[key])
            else:
                # With no valid box Astropy sets power=-inf and leaves its
                # remaining buffers uninitialized; compare all defined fields.
                use = slice(None) if key in ('power', 'period') else np.isfinite(expected.power)
                np.testing.assert_array_equal(actual[key][use], expected[key][use], err_msg=key)

    def test_native_compiles_and_matches_installed_astropy(self):
        self.assertTrue(bls.UPSTREAM_MATCHES)
        self.assertIsNotNone(bls.kernel(), 'Test host must exercise the accelerated kernel')

    def test_all_periodogram_fields_are_exact_for_random_gapped_and_duplicate_times(self):
        rng = np.random.default_rng(19076)
        for seed in range(12):
            t = np.sort(rng.uniform(0, [27., 120., 1200.][seed % 3], 500 + seed*73))
            t = np.sort(np.r_[t, t[::17]]) + 2500
            y = rng.normal(1., .01, len(t))
            if seed == 0: y[:] = 1.  # Equal-score ties retain the upstream first window.
            e = rng.uniform(.001, .1, len(t))
            periods = np.r_[rng.uniform(.5, 30, 213), .5, 1., 2., 15., 30.]
            for objective, oversample in [('snr', 10), ('snr', 20), ('likelihood', 10)]:
                with self.subTest(seed=seed, objective=objective, oversample=oversample):
                    a, b = AstropyBLS(t, y, e), bls.BoxLeastSquares(t, y, e)
                    expected = a.power(periods, [.02, .04, .125], objective=objective, oversample=oversample)
                    self.assert_same(b.power(periods, [.02, .04, .125], objective=objective, oversample=oversample), expected)
                    self.assertEqual(b.execution, 'exact-sorted-cycle-reuse-v1')

    def test_cycle_boundaries_and_adjacent_floats_keep_original_bins_and_ties(self):
        rng = np.random.default_rng(90)
        for period in [.5, .7363, 1., np.pi, 13.125, 19.999999]:
            boundary = np.arange(0, 2000, 7, dtype=float)*period
            t = np.sort(np.r_[boundary, np.nextafter(boundary, -np.inf),
                              np.nextafter(boundary, np.inf), boundary + .0001, boundary + period*.4])
            t -= t.min()
            y, e = rng.normal(1, .01, len(t)), rng.uniform(.001, .02, len(t))
            for oversample in (10, 20):
                with self.subTest(period=period, oversample=oversample):
                    a, b = AstropyBLS(t, y, e), bls.BoxLeastSquares(t, y, e)
                    periods = [np.nextafter(period, 0.), period, np.nextafter(period, np.inf)]
                    self.assert_same(b.power(periods, [.02, .1], objective='snr', oversample=oversample),
                                     a.power(periods, [.02, .1], objective='snr', oversample=oversample))

    def test_fallback_preserves_units_unsorted_data_missing_compiler_and_changed_upstream(self):
        rng = np.random.default_rng(18)
        t = np.arange(400)*.02
        y, e = rng.normal(1, .001, len(t)), np.full(len(t), .001)
        cases = [(t[::-1], y, e), (t*u.day, y, e), (t, y, None)]
        for time, flux, errors in cases:
            a, b = AstropyBLS(time, flux, errors), bls.BoxLeastSquares(time, flux, errors)
            with patch.object(bls, 'kernel', side_effect=AssertionError('Unsupported input reached native code')):
                self.assert_same(b.power([1., 2.], [.05], objective='snr'), a.power([1., 2.], [.05], objective='snr'))
        for unavailable in (patch.object(bls, 'kernel', return_value=None), patch.object(bls, 'UPSTREAM_MATCHES', False)):
            with unavailable:
                self.assert_same(bls.BoxLeastSquares(t, y, e).power([1., 2.], [.05], objective='snr'),
                                 AstropyBLS(t, y, e).power([1., 2.], [.05], objective='snr'))

    def test_score_guard_preserves_near_ties_and_widely_scaled_weights(self):
        rng = np.random.default_rng(992)
        t = np.arange(2500, dtype=float)*.01
        flux = rng.normal(0, 1, len(t))
        periods = np.r_[np.linspace(.5, 12, 271), np.nextafter(2., 0.), 2., np.nextafter(2., np.inf)]
        for scale in (1e-100, 1e-10, 1., 1e10, 1e100):
            y, e = flux*scale, rng.uniform(.5, 1.5, len(t))*scale
            with self.subTest(scale=scale):
                self.assert_same(bls.BoxLeastSquares(t, y, e).power(periods, [.02, .1, .2], objective='snr'),
                                 AstropyBLS(t, y, e).power(periods, [.02, .1, .2], objective='snr'))


if __name__ == '__main__': unittest.main()
