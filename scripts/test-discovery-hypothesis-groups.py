"""Regression cases for cross-campaign display grouping without label merging."""
from pathlib import Path
import itertools
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/worker'))
from app.discovery.hypothesis_groups import group_hypotheses
from app.discovery.science import same_signal


def row(identity, sectors, period=2., epoch=0., duration=2., extraction='A', snr=10):
    return {'id': identity, 'extraction': extraction, 'sectors': sectors, 'snr': snr,
            'ephemeris': {'period_days': period, 'epoch_btjd': epoch, 'duration_hours': duration}}


class Groups(unittest.TestCase):
    def setUp(self):
        self.coverage = {'A': {1: np.arange(0, 20, .01), 2: np.arange(1000, 1020, .01)},
                         'B': {1: np.arange(0, 20, .004), 2: np.arange(1000, 1020, .004)}}

    def test_short_campaign_drift_uses_shared_observations(self):
        long = row('long', [1, 2])
        short = row('short', [1], period=2.0004)
        self.assertFalse(same_signal(long['ephemeris'], short['ephemeris'],
                                    np.concatenate(list(self.coverage['A'].values()))))
        result = group_hypotheses([short, long], self.coverage)
        self.assertEqual(result['groups'][0]['member_ids'], ['long', 'short'])
        self.assertEqual(result['groups'][0]['links'][0]['shared_sectors'], [1])
        self.assertEqual(result['input_hypotheses'], 2)

    def test_harmonics_and_distinct_phases_remain_separate(self):
        rows = [row('planet', [1, 2]), row('harmonic', [1], period=4.),
                row('other-phase', [1], epoch=.5), row('near-resonance', [1], period=2.1)]
        result = group_hypotheses(rows, self.coverage)
        self.assertEqual(len(result['groups']), 4)

    def test_disjoint_seasons_need_an_observed_anchor(self):
        a, b = row('a', [1]), row('b', [2])
        self.assertEqual(len(group_hypotheses([a, b], self.coverage)['groups']), 2)
        joined = group_hypotheses([a, b, row('all', [1, 2])], self.coverage)
        self.assertEqual(joined['groups'][0]['member_ids'], ['a', 'all', 'b'])

    def test_no_transitive_chain_merging_and_order_independent(self):
        rows = [row('a', [1], epoch=0, duration=2.4), row('b', [1], epoch=.015, duration=2.4),
                row('c', [1], epoch=.03, duration=2.4)]
        expected = group_hypotheses(rows, self.coverage)
        self.assertEqual(len(expected['groups']), 2)
        for permutation in itertools.permutations(rows):
            self.assertEqual(group_hypotheses(list(permutation), self.coverage), expected)

    def test_different_extraction_grids_both_must_match(self):
        rows = [row('a', [1]), row('b', [1], extraction='B')]
        self.assertEqual(len(group_hypotheses(rows, self.coverage)['groups']), 1)
        # A second extraction with no in-transit observations cannot support
        # a merge just because the first extraction contains those events.
        self.coverage['B'][1] = self.coverage['B'][1][
            abs((self.coverage['B'][1] + 1) % 2 - 1) > .2]
        self.assertEqual(len(group_hypotheses(rows, self.coverage)['groups']), 2)

    def test_repeated_photons_and_single_transits_do_not_supply_support(self):
        coverage = {'A': {1: np.array([0., 0., 2., 2.])}}
        self.assertEqual(len(group_hypotheses([row('a', [1]), row('b', [1])], coverage)['groups']), 2)
        coverage['A'][1] = np.arange(0, 1, .001)
        self.assertEqual(len(group_hypotheses([row('a', [1]), row('b', [1])], coverage)['groups']), 2)

    def test_invalid_or_duplicate_evidence_is_not_silently_dropped(self):
        with self.assertRaisesRegex(ValueError, 'unique'):
            group_hypotheses([row('a', [1]), row('a', [1])], self.coverage)
        with self.assertRaisesRegex(ValueError, 'finite'):
            group_hypotheses([row('a', [1], period=float('nan'))], self.coverage)
        with self.assertRaises(KeyError):
            group_hypotheses([row('a', [99])], self.coverage)


if __name__ == '__main__':
    unittest.main()
