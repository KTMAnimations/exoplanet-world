import copy
import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import alias_search, joint
from app.discovery.science import phase


class AliasSearchTests(unittest.TestCase):
    def test_short_transit_is_recovered_from_a_long_third_harmonic_seed(self):
        self.assert_alias_recovery(3)

    def test_short_transit_is_recovered_from_a_fifth_harmonic_seed(self):
        self.assert_alias_recovery(5)

    def assert_alias_recovery(self, ratio):
        # Synthetic timing, unrelated to any benchmark target. The old search
        # covers neither the true period nor this sub-hour transit duration.
        rng = np.random.default_rng(604)
        period, epoch, duration = .9137, .326, .75 / 24
        t = np.arange(0., 12., 10 / 1440)
        e = np.full(len(t), .0004)
        f = 1 + rng.normal(0, e)
        f[abs(phase(t, period, epoch)) < duration / 2] -= .003
        seed = {'period_days': ratio * period + .001, 'epoch_btjd': epoch, 'duration_hours': 4.8}
        _, old_windows = joint.period_peaks(t, f, e, seed, 12.)
        self.assertFalse(any(w['period_min'] <= period <= w['period_max'] for w in old_windows))
        checkpoints = []
        peaks, bands = alias_search.period_peaks(t, f, e, seed, 12.,
            checkpoint=lambda p, b: checkpoints.append(copy.deepcopy((p, b))))
        matches = [p for p in peaks if abs(p['period'] - period) / period < .001
                   and abs(phase(np.array([p['transit_time']]), period, epoch)[0]) < duration / 2]
        self.assertTrue(matches)
        best = max(matches, key=lambda p: p['power'])
        self.assertLessEqual(abs(best['duration'] - duration), duration * .25)
        self.assertTrue(any(w['period_min'] <= period <= w['period_max']
                            and duration in w['durations'] for w in bands))
        self.assertEqual(len(checkpoints), len(bands))
        self.assertEqual(checkpoints[-1][1], bands)
        self.assertEqual(sorted(checkpoints[-1][0], key=lambda p: p['power'], reverse=True), peaks)
        self.assertEqual(len(checkpoints[0][1]), 1)

    def test_every_band_bounds_drift_by_its_shortest_duration(self):
        for seed_period, seed_hours in ((1.3, 6.), (9.7, 1.), (21., 3.)):
            with self.subTest(period=seed_period):
                seed = dict(period_days=seed_period, epoch_btjd=1., duration_hours=seed_hours)
                bands = alias_search.search_plan(seed, 27., 900.)
                for band in bands:
                    drift = band['period_step'] * 900 / band['period_min']
                    self.assertLessEqual(drift, min(band['durations']) * .1 * (1 + 1e-12))
                    self.assertTrue(all(d < .2 * band['period_min'] for d in band['durations']))
                    self.assertLessEqual(band['trials'], 200000)
                self.assertLessEqual(sum(b['trials'] for b in bands), 1000000)

    def test_catalog_values_cannot_change_search_plan(self):
        seed = dict(period_days=3., epoch_btjd=1., duration_hours=2.)
        contaminated = {**seed, 'matches': [{'period': 17.}], 'reference_period': 17.,
                        'label': 'planet', 'decision': {'review_alert': True}}
        before = copy.deepcopy(contaminated)
        self.assertEqual(alias_search.search_plan(seed, 27., 500.),
                         alias_search.search_plan(contaminated, 27., 500.))
        self.assertEqual(contaminated, before)

    def test_cap_fails_before_any_periodogram_instead_of_coarsening(self):
        seed = dict(period_days=3., epoch_btjd=1., duration_hours=6.)
        with patch.object(alias_search, 'BoxLeastSquares') as model:
            with self.assertRaisesRegex(ValueError, 'trial budget'):
                alias_search.period_peaks(np.array([0., 2600.]), np.ones(2), np.ones(2), seed, 2.)
        model.assert_not_called()

    def test_out_of_range_neighborhoods_and_invalid_spans_are_explicit(self):
        seed = dict(period_days=600., epoch_btjd=1., duration_hours=2.)
        with self.assertRaisesRegex(ValueError, 'coverage'):
            alias_search.search_plan(seed, 27., 500.)
        for span in (0., -1., float('nan'), float('inf')):
            with self.subTest(span=span), self.assertRaisesRegex(ValueError, 'time spans'):
                alias_search.search_plan({**seed, 'period_days': 3.}, span, 500.)


if __name__ == '__main__':
    unittest.main()
