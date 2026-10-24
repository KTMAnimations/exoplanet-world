"""Published preprocessing must protect transit photons and long events."""
import unittest

import numpy as np

from app.discovery.science import enhanced_search


def curve(t, flux, error):
    return dict(time=t, flux=flux, raw=flux.copy(), error=np.full(len(t), error),
                sector=np.ones(len(t), int),
                metadata={'input_cadences': len(t), 'retained_cadences': len(t)})


class RecallPreprocessing(unittest.TestCase):
    def test_bright_flare_is_excluded_before_trending_without_removing_transit_cadences(self):
        rng = np.random.default_rng(7311)
        t = np.arange(0., 27., .005)
        period, epoch, duration = 3.491, .8, .06
        inside = abs((t - epoch + period / 2) % period - period / 2) < duration / 2
        flux = 1 + rng.normal(0., .0003, len(t)) - .003 * inside
        flare = 2317
        flux[flare] += .5
        found = enhanced_search([curve(t, flux, .0003)], {'signals': [], 'checks': []},
            {'period_min': .5, 'period_max': 6., 'trend_days': 2., 'upper_outlier_sigma': 3.,
             'trend_sigma': 3., 'trend_iterations': 3}, lambda *_: None)
        rows = found['csv_data']
        np.testing.assert_array_equal(rows[:, 0], t)
        np.testing.assert_array_equal(rows[:, 2], flux)
        self.assertEqual(len(rows), len(t))
        self.assertTrue(np.all(rows[inside, 6] == 1))
        self.assertEqual(rows[flare, 6], 0)
        self.assertTrue(any(abs(c['period_days'] / period - 1) < .003 for c in found['candidates']))
        self.assertGreater(np.min(rows[~inside, 3]), .98)
        self.assertTrue(found['search_policy']['upper_outlier_clipping']['original_cadences_preserved'])

    def test_extended_duration_search_recovers_long_giant_star_transit(self):
        rng = np.random.default_rng(8712)
        t = np.arange(0., 40., .02)
        period, epoch, duration = 9.7, 2., 16 / 24
        inside = abs((t - epoch + period / 2) % period - period / 2) < duration / 2
        flux = 1 + rng.normal(0., .0001, len(t)) - .001 * inside
        found = enhanced_search([curve(t, flux, .0001)], {'signals': [], 'checks': []},
            {'period_min': 5., 'period_max': 15., 'trend_days': 10., 'max_duration_hours': 24.,
             'trend_sigma': 3., 'trend_iterations': 3}, lambda *_: None)
        matched = [c for c in found['candidates'] if abs(c['period_days'] / period - 1) < .003]
        self.assertTrue(matched)
        self.assertGreater(matched[0]['duration_hours'], 12.)
        self.assertGreaterEqual(matched[0]['transits'], 3)


if __name__ == '__main__':
    unittest.main()
