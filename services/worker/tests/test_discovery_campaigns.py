import unittest
from unittest.mock import patch

import numpy as np

from app.discovery.campaigns import plan_campaigns


def curve(sector, start, length=20., cadence=.02):
    t = np.arange(start, start + length, cadence)
    # Deliberately omit flux/error/target metadata: planning cannot need them.
    return {'time': t, 'sector': np.full(len(t), sector)}


OPTIONS = {'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False}


class CampaignPlanning(unittest.TestCase):
    def test_older_observations_and_long_seasons_are_preserved(self):
        curves = [curve(14 + i, 27. * i) for i in range(13)] + [curve(77, 2500.)]
        before = [c['time'].copy() for c in curves]
        result = plan_campaigns(curves, OPTIONS)
        seasons = [g['sectors'] for g in result['groups'] if 'observing_season' in g['roles']]
        self.assertIn(list(range(14, 27)), seasons)
        self.assertIn([77], seasons)
        self.assertEqual(result['omitted_sectors'], [])
        self.assertEqual({g['sectors'][0] for g in result['groups'] if 'individual' in g['roles']}, set(range(14, 27)) | {77})
        for c, prior in zip(curves, before):
            np.testing.assert_array_equal(c['time'], prior)

    def test_dates_determine_order_even_for_special_sector_identifiers(self):
        curves = [curve(98, 100.), curve(1751, 130.), curve(100, 160.)]
        a = plan_campaigns(curves, OPTIONS)
        b = plan_campaigns(list(reversed(curves)), {**OPTIONS, 'references': [{'period': 99.}]})
        self.assertEqual(a, b)
        self.assertEqual(a['input_sectors'], [98, 1751, 100])

    def test_overlapping_extractions_are_not_new_independent_campaign_data(self):
        result = plan_campaigns([curve(99, 100.), curve(1751, 110.), curve(100, 140.)], OPTIONS)
        for group in result['groups']:
            self.assertFalse({99, 1751} <= set(group['sectors']))
        self.assertEqual(result['boundaries'][0]['reason'], 'overlapping_intervals')

    def test_budget_splitting_recurses_without_dropping_earlier_sectors(self):
        def bounded(curves, options):
            # Model a budget allowing at most two adjacent observations.
            selected = curves[-2:]
            labels = lambda items: [int(c['sector'][0]) for c in items]
            return selected, {'selected_sectors': labels(selected), 'omitted_sectors': labels(curves[:-2])}
        with patch('app.discovery.campaigns.bounded_combined_curves', side_effect=bounded):
            result = plan_campaigns([curve(s, s * 27.) for s in range(1, 6)], OPTIONS)
        seasons = [g['sectors'] for g in result['groups'] if 'observing_season' in g['roles']]
        self.assertEqual(seasons, [[1], [4, 5], [2, 3]])
        self.assertEqual({s for group in seasons for s in group}, set(range(1, 6)))

    def test_long_baseline_and_recent_lanes_are_retained(self):
        result = plan_campaigns([curve(1, 0.), curve(2, 300.)], OPTIONS)
        combined = next(g for g in result['groups'] if g['sectors'] == [1, 2])
        self.assertEqual(combined['roles'], ['recent', 'combined'])
        self.assertNotIn('observing_season', combined['roles'])

    def test_unsearchable_input_is_reported_without_claiming_search_coverage(self):
        result = plan_campaigns([curve(1, 0., length=.1)], OPTIONS)
        self.assertEqual(result['input_sectors'], [1])
        self.assertEqual(result['unsearchable_sectors'], [1])
        self.assertFalse(result['groups'][0]['within_search_budget'])
        self.assertEqual(result['groups'][0]['roles'], ['individual'])

    def test_invalid_or_duplicate_input_identities_are_explicit(self):
        c = curve(1, 1.)
        for curves in ([c, c], [{'time': c['time'][::-1], 'sector': c['sector']}],
                       [{'time': [], 'sector': []}]):
            with self.subTest(curves=len(curves)), self.assertRaises(ValueError):
                plan_campaigns(curves, OPTIONS)


if __name__ == '__main__':
    unittest.main()
