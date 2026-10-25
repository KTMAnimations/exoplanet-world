import copy
import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import joint, seeded_coverage as coverage


class SeededCoverageTests(unittest.TestCase):
    def test_only_measured_timing_enters_followup(self):
        candidate = {'period_days': 3., 'epoch_btjd': 2., 'duration_hours': 1.5,
                     'matches': [{'period': 17.}], 'vetting': {'status': 'clear'},
                     'label': 'planet', 'reference_epoch': 22.}
        original = copy.deepcopy(candidate)
        self.assertEqual(coverage.blind_seed(candidate),
                         {'period_days': 3., 'epoch_btjd': 2., 'duration_hours': 1.5})
        self.assertEqual(candidate, original)
        for value in (None, float('nan'), float('inf'), True, '3', 0., -1.):
            with self.subTest(value=value), self.assertRaises(ValueError):
                coverage.blind_seed({**candidate, 'period_days': value})

    def test_native_photons_exactly_replay_search_across_gaps_and_masks(self):
        rng = np.random.default_rng(360)
        curves = []
        for sector, start in ((1, 0.), (4, 83.)):
            t = start + np.arange(4000) / 720
            flux = 1 + .001 * np.sin(t) + rng.normal(0, .0003, len(t))
            flux[abs((t + .5) % 2.5 - 1.25) < .04] -= .002
            flux[120] = np.nan
            curves.append(dict(time=t, raw=flux.copy(), flux=flux,
                               error=np.full(len(t), .0003), sector=sector))
        original = copy.deepcopy(curves)
        seed = {'period_days': 2.5, 'epoch_btjd': .75, 'duration_hours': 1.92}
        masks = [{'period': 4., 'transit_time': 1., 'duration': .07}]
        rows = coverage.native_photometry(curves, seed, masks)
        coverage.verify_binned_replay(rows, joint.prepare(curves, seed, masks))
        short_rows = coverage.native_photometry(curves, seed, masks, window_days=.25)
        coverage.verify_binned_replay(short_rows, joint.prepare(curves, seed, masks, window_days=.25))
        self.assertFalse(np.array_equal(short_rows[:, 3], rows[:, 3]))
        # Deliberately different trend policies must never silently share checks.
        with self.assertRaises(AssertionError):
            coverage.verify_binned_replay(short_rows, joint.prepare(curves, seed, masks))
        self.assertEqual(len(rows), sum(np.isfinite(c['flux']).sum() for c in curves))
        damaged = rows.copy(); damaged[300, 3] += .001
        with self.assertRaises(AssertionError):
            coverage.verify_binned_replay(damaged, joint.prepare(curves, seed, masks))
        for old, new in zip(original, curves):
            for key in ('time', 'raw', 'flux', 'error'):
                np.testing.assert_array_equal(old[key], new[key])

    def test_alternatives_are_not_masked_as_companions_and_checkpoints_are_partial(self):
        seed = {'period_days': 3., 'epoch_btjd': 1., 'duration_hours': 2.}
        peaks = [{'period': p, 'transit_time': 1., 'duration': .08, 'depth': .001} for p in (3., 6.)]
        rows = np.ones((200, 7)); rows[:, 0] = np.arange(200) / 10
        seen, checkpoints = [], []
        def vet(data, proposal, context):
            self.assertEqual(context['candidates'], [proposal])
            self.assertFalse(proposal['_mask_all'])
            seen.append(proposal['period_days'])
            proposal['vetting'] = {'status': 'concern', 'checks': [], 'metrics': {}}
        with patch.object(joint, 'prepare', return_value=[rows[:, 0]] * 4), \
                patch.object(joint, 'period_peaks', return_value=(peaks, [])) as search, \
                patch.object(coverage, 'native_photometry', return_value=rows), \
                patch.object(coverage, 'verify_binned_replay'), \
                patch.object(coverage.science, 'same_signal', return_value=False), \
                patch.object(coverage.screening_execution, 'vet_candidate', side_effect=vet):
            result = coverage.follow_seed([], {**seed, 'matches': [{'period': 17.}]}, 27., {'tic': '123'},
                checkpoint=lambda value: checkpoints.append(copy.deepcopy(value)))
        self.assertEqual(search.call_args.args[3], seed)
        self.assertEqual(seen, [3., 6.])
        self.assertEqual([len(c['candidates']) for c in checkpoints], [1, 2])
        self.assertEqual([c['rank'] for c in result['candidates']], [1, 2])


if __name__ == '__main__':
    unittest.main()
