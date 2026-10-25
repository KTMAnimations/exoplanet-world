import copy
import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import additional_search as additional


class AdditionalSearchTests(unittest.TestCase):
    def fixture(self):
        t = np.arange(0, 20, 1 / 720)
        curve = dict(time=t, raw=np.ones(len(t)), flux=np.ones(len(t)),
                     error=np.full(len(t), .001), sector=1)
        seed = dict(period_days=2., epoch_btjd=1., duration_hours=2.)
        return curve, seed

    def test_catalogue_fields_do_not_supply_masking_evidence(self):
        _, seed = self.fixture()
        candidates = [{**seed, 'snr': 6., 'transits': 20, 'matches': [{'source': 'Confirmed'}]},
                      {**seed, 'vetting': {'metrics': {'MES': 20., 'N_transit': 1}}},
                      {**seed, 'duration_hours': 16., 'snr': 20., 'transits': 10},
                      {**seed, 'snr': float('inf'), 'transits': 10},
                      {**seed, 'vetting': {'metrics': {'MES': 20., 'N_transit': 3}}, 'label': 'negative'}]
        self.assertEqual(additional.supported_companions(candidates),
                         [{**seed, 'snr': 20., 'transits': 3.}])

    def test_companion_masks_report_blends_without_mutating_input(self):
        curve, seed = self.fixture()
        snapshot = copy.deepcopy(curve)
        companion = dict(period_days=5., epoch_btjd=1., duration_hours=3., snr=20., transits=4)
        selected, receipt = additional.companion_view([curve], seed, [companion])
        self.assertGreater(receipt['sectors'][0]['excluded_seed_window_cadences'], 0)
        self.assertEqual(receipt['state'], 'sufficient')
        self.assertGreaterEqual(receipt['remaining_seed_events'], 2)
        self.assertLess(len(selected[0]['time']), len(curve['time']))
        for key in ('time', 'raw', 'flux', 'error'):
            np.testing.assert_array_equal(curve[key], snapshot[key])

    def test_erased_harmonic_is_unresolved_and_never_vetted_as_negative(self):
        curve, seed = self.fixture()
        companion = {**seed, 'period_days': 1., 'snr': 20., 'transits': 20}
        with patch.object(additional.joint, 'prepare') as prepare:
            result = additional.follow_view([curve], seed, 20., {'tic': '1'}, companions=[companion])
        self.assertEqual(result['state'], 'insufficient_unblended_coverage')
        self.assertEqual(result['alternatives'], [])
        prepare.assert_not_called()

    def test_each_alternative_gets_its_own_native_check_and_no_success_stop(self):
        curve, seed = self.fixture()
        peaks = [dict(period=p, transit_time=1., duration=.05, depth=.001, power=10 - p) for p in (2., 3.)]
        calls, checkpoints = [], []
        def measure(curves, measured_seed, selected, bands, context, **kwargs):
            self.assertEqual(kwargs['window_days'], .25)
            self.assertEqual(len(selected), 1)
            calls.append(selected[0]['period'])
            value = {'candidates': [{'period_days': selected[0]['period'], 'decision': {'review_alert': True}}]}
            kwargs['checkpoint'](value)
            return value
        with patch.object(additional.joint, 'prepare', return_value=[curve['time']] * 4) as prepare, \
                patch.object(additional.alias_search, 'period_peaks', return_value=(peaks, [])), \
                patch.object(additional.seeded_coverage, 'measure_peaks', side_effect=measure):
            result = additional.follow_view([curve], seed, 20., {'tic': '1'}, window_days=.25,
                checkpoint=lambda r: checkpoints.append(copy.deepcopy(r)))
        self.assertEqual(prepare.call_args.kwargs['window_days'], .25)
        self.assertEqual(calls, [2., 3.])
        self.assertEqual(result['state'], 'complete')
        self.assertTrue(any(r['state'] == 'checking' for r in checkpoints))
        self.assertEqual(result['alternatives'][0]['native']['candidates'][0]['period_days'], 2.)
        self.assertEqual(result['alternatives'][1]['native']['candidates'][0]['period_days'], 3.)


if __name__ == '__main__':
    unittest.main()
