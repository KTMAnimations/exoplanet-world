import unittest
import numpy as np
from discovery_sho import sho_trend_model


class PublishedSHO(unittest.TestCase):
    def test_masked_transits_and_original_measurements_are_preserved(self):
        rng = np.random.default_rng(76)
        t = np.arange(0., 12., .01)
        mask = abs((t - .37 + 1.5) % 3. - 1.5) < .06
        baseline = 1 + .006 * np.sin(2 * np.pi * t / 2.7)
        flux = baseline - .004 * mask + rng.normal(0., .0003, len(t))
        errors = np.full(len(t), .0003)
        saved = flux.copy(), errors.copy()
        model, record = sho_trend_model(t, errors, np.ones(len(t)), mask)
        trend = model(t, flux, np.ones(len(t)))
        depth = np.median(flux[~mask] / trend[~mask]) - np.median(flux[mask] / trend[mask])
        self.assertGreater(depth, .0036)
        self.assertLess(np.std((flux / trend)[~mask]), .0004)
        np.testing.assert_array_equal(flux, saved[0])
        np.testing.assert_array_equal(errors, saved[1])
        np.testing.assert_array_equal(trend, model(t, flux, np.ones(len(t)), mask=np.ones(len(t), bool)))
        self.assertEqual(record['seed_masked_cadences'], int(mask.sum()))
        self.assertEqual(len(record['sectors']), 1)

    def test_invalid_errors_or_changed_cadence_identity_are_explicit(self):
        t = np.arange(0., 4., .01)
        e = np.full(len(t), .001)
        with self.assertRaisesRegex(ValueError, 'positive measurement errors'):
            sho_trend_model(t, e * 0, np.ones(len(t)), np.zeros(len(t), bool))
        model, _ = sho_trend_model(t, e, np.ones(len(t)), np.zeros(len(t), bool))
        with self.assertRaisesRegex(ValueError, 'cadence identity'):
            model(t + .01, np.ones(len(t)), np.ones(len(t)))


if __name__ == '__main__':
    unittest.main()
