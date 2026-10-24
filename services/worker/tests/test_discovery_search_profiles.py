import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import science, search_profiles as profiles


def inputs():
    t = np.arange(0, 10, .01)
    return [{'time': t, 'flux': np.ones(len(t)), 'raw': np.ones(len(t)),
             'error': np.full(len(t), .001), 'sector': np.ones(len(t), int),
             'metadata': {'input_cadences': len(t), 'retained_cadences': len(t)}}]


OPTIONS = {'period_min': .5, 'period_max': 5., 'trend_days': 2., 'mask_known': False}
KNOWN = {'signals': [], 'checks': []}


class SearchProfiles(unittest.TestCase):
    def test_original_and_supplemental_methods_do_not_patch_global_science(self):
        original = science.detrend
        selected = []
        def compute(curves, known, options, progress, *, trend_model=None):
            self.assertIs(science.detrend, original)
            selected.append((options, trend_model))
            return {'candidates': [], 'csv_data': np.zeros((1, 7))}
        with patch.object(science, 'enhanced_search', side_effect=compute):
            result = profiles.run_group(inputs(), KNOWN, OPTIONS, profiles=profiles.BASE_PROFILES)
        self.assertEqual(result['state'], 'complete')
        self.assertIsNone(selected[0][1])
        self.assertEqual(selected[0][0], OPTIONS)
        self.assertEqual([s[0]['trend_days'] for s in selected], [2., .25, 1.])
        self.assertTrue(all(callable(s[1]) for s in selected[1:]))
        self.assertIs(science.detrend, original)

    def test_failed_supplement_keeps_successes_and_resume_rejects_changed_input(self):
        def compute(curves, known, options, progress, **kwargs):
            if options['trend_days'] == .25:
                raise ValueError('Unsupported trend')
            return {'candidates': [], 'csv_data': np.zeros((1, 7))}
        with patch.object(science, 'enhanced_search', side_effect=compute):
            result = profiles.run_group(inputs(), KNOWN, OPTIONS, profiles=profiles.BASE_PROFILES)
        self.assertEqual(result['state'], 'partial')
        self.assertEqual(set(result['profiles']), {'original', 'fixed-biweight-one-day'})
        self.assertIn('fixed-biweight-quarter-day', result['failures'])
        with patch.object(science, 'enhanced_search', side_effect=AssertionError('Completed profiles must not run again')):
            resumed = profiles.run_group(inputs(), KNOWN, OPTIONS,
                profiles=tuple(result['profiles']), completed=result['profiles'])
        self.assertEqual(resumed['state'], 'complete')
        changed = inputs()
        changed[0]['error'][0] *= 2
        with self.assertRaisesRegex(ValueError, 'different inputs'):
            profiles.run_group(changed, KNOWN, OPTIONS, completed=result['profiles'])

    def test_sho_seed_must_belong_to_same_photons_and_search_scope(self):
        with patch.object(science, 'enhanced_search', return_value={'candidates': []}):
            seed = profiles.run_profile(inputs(), KNOWN, OPTIONS, 'fixed-biweight-quarter-day')
        with self.assertRaisesRegex(ValueError, 'exactly the same'):
            profiles.run_profile(inputs(), KNOWN, {**OPTIONS, 'period_max': 7.}, 'fixed-sho', seed=seed)
        altered = inputs()
        altered[0]['flux'][10] *= .99
        with self.assertRaisesRegex(ValueError, 'exactly the same'):
            profiles.run_profile(altered, KNOWN, OPTIONS, 'fixed-sho', seed=seed)
        with self.assertRaisesRegex(ValueError, 'before SHO'):
            profiles.run_group(inputs(), KNOWN, OPTIONS, profiles=['fixed-sho', 'fixed-biweight-quarter-day'])


if __name__ == '__main__':
    unittest.main()
