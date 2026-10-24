"""Input priority must preserve evidence and direct grouping support."""
from copy import deepcopy
from itertools import permutations
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).resolve().parents[1] / 'services/worker')]
from discovery_raven_selection import select_hypotheses


def row(identity, variant, *, sectors=(1,), snr=10, epoch=0):
    return {'id': identity, 'variant': variant, 'sectors': list(sectors), 'extraction': 'A', 'snr': snr,
            'ephemeris': {'period_days': 2., 'epoch_btjd': epoch, 'duration_hours': 2.4}}


class Selection(unittest.TestCase):
    def setUp(self):
        self.coverage = {'A': {1: np.arange(0, 20, .01), 2: np.arange(30, 50, .01)}}

    def test_original_wins_ties_without_deleting_or_mutating_fits(self):
        rows = [row('a-fitted', 'fitted'), row('z-original', 'original')]
        before = deepcopy(rows)
        result = select_hypotheses(rows, self.coverage)
        self.assertEqual(result['groups'][0]['anchor_id'], 'z-original')
        self.assertEqual(set(result['groups'][0]['member_ids']), {'a-fitted', 'z-original'})
        self.assertEqual(result['groups'][0]['links'][0]['member_id'], 'a-fitted')
        self.assertEqual(rows, before)

    def test_observed_coverage_and_snr_still_take_priority(self):
        original = row('original', 'original')
        for fitted in (row('fitted', 'fitted', sectors=(1, 2)), row('fitted', 'fitted', snr=20)):
            with self.subTest(fitted=fitted):
                result = select_hypotheses([original, fitted], self.coverage)
                self.assertEqual(result['groups'][0]['anchor_id'], 'fitted')

    def test_direct_overlap_is_recomputed_and_input_order_irrelevant(self):
        rows = [row('fitted', 'fitted', epoch=0), row('original', 'original', epoch=.015),
                row('distant', 'fitted', epoch=.045)]
        expected = select_hypotheses(rows, self.coverage)
        self.assertEqual(len(expected['groups']), 2)
        self.assertEqual({g['anchor_id'] for g in expected['groups']}, {'original', 'distant'})
        self.assertEqual(sum(len(g['member_ids']) for g in expected['groups']), 3)
        for values in permutations(rows):
            self.assertEqual(select_hypotheses(values, self.coverage), expected)

    def test_variant_and_identity_errors_fail_instead_of_losing_evidence(self):
        for rows in ([row('same', 'original'), row('same', 'fitted')],
                     [row('id', 'unknown')], [row('', 'original')]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                select_hypotheses(rows, self.coverage)


if __name__ == '__main__':
    unittest.main()
