import copy
import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import additional_pipeline as pipeline


OPTIONS = {'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False}


def native_support(snr=40., events=4):
    return {'metrics': {'MES': snr, 'N_transit': events},
            'checks': [{'test': name, 'status': 'clear'} for name in sorted(pipeline.MASK_SUPPORT_CHECKS)]}


def fixture():
    curves = []
    for sector, start in ((1, 0.), (2, 700.)):
        t = np.arange(start, start + 20., .02)
        curves.append(dict(time=t, raw=np.ones(len(t)), flux=np.ones(len(t)),
                           error=np.full(len(t), .001), sector=np.full(len(t), sector)))
    candidate = dict(rank=1, period_days=2., epoch_btjd=1., duration_hours=2., snr=5., transits=10)
    records = {'one': {'extraction': 'SPOC', 'sectors': [1], 'state': 'complete',
                       'result': {'candidates': [candidate]}}}
    return {'SPOC': curves}, records


class AdditionalPipelineTests(unittest.TestCase):
    def test_same_schedule_ignores_catalogue_and_prior_review_decisions(self):
        extractions, records = fixture()
        before = copy.deepcopy(records)
        first = pipeline.plan(extractions, records, OPTIONS)
        candidate = records['one']['result']['candidates'][0]
        candidate.update(label='confirmed', matches=[{'period': 99.}], decision={'review_alert': True})
        second = pipeline.plan(extractions, records, OPTIONS)
        self.assertEqual(first, second)
        self.assertEqual(before['one']['result']['candidates'][0]['period_days'], candidate['period_days'])
        self.assertEqual({tuple(t['sectors']) for t in first['tasks']},
                         {tuple(g['sectors']) for g in first['campaigns']})
        for campaign in first['campaigns']:
            self.assertEqual({t['window_days'] for t in first['tasks'] if t['group'] == campaign['key']}, {.25, 2.})
        self.assertEqual(len({t['id'] for t in first['tasks']}), len(first['tasks']))

    def test_companions_cannot_be_projected_from_another_campaign(self):
        extractions, records = fixture()
        companion = dict(rank=2, period_days=5., epoch_btjd=.4, duration_hours=3., snr=40., transits=4)
        companion['vetting'] = native_support()
        records['one']['result']['candidates'].append(companion)
        result = pipeline.plan(extractions, records, OPTIONS)
        target = next(s for s in result['seeds'] if s['candidate']['period_days'] == 2.)
        tasks = [t for t in result['tasks'] if t['seed']['id'] == target['id']]
        self.assertTrue(any(t['view'] == 'companion-masked' and t['sectors'] == [1] for t in tasks))
        self.assertTrue(all(not t['companions'] for t in tasks if t['sectors'] != [1]))
        self.assertTrue(all(t['seed']['candidate'] not in t['companions'] for t in tasks))
        self.assertTrue(any(t['view'] == 'unmasked' and t['sectors'] == [1] for t in tasks))

    def test_fit_retains_own_companion_support_without_multiplying_original_seeds(self):
        extractions, records = fixture()
        fitted = dict(period_days=4., epoch_btjd=.7, duration_hours=1.)
        records['one']['result']['fitted_flux_vetting'] = [
            {'state': 'evaluated', 'original_rank': 1, 'fitted_ephemeris': fitted,
             'vetting': native_support(12., 4)}]
        result = pipeline.plan(extractions, records, OPTIONS)
        self.assertEqual(len(result['seeds']), 1)
        self.assertTrue(result['seeds'][0]['id'].endswith('original-1'))
        masks = [c for t in result['tasks'] for c in t['companions']]
        self.assertTrue(any(c['period_days'] == 4. and c['snr'] == 12. for c in masks))
        self.assertTrue(all(c['period_days'] != 2. for c in masks))  # Original is below support threshold.

    def test_execute_uses_exact_declared_source_and_view(self):
        extractions, records = fixture()
        result = pipeline.plan(extractions, records, OPTIONS)
        task = next(t for t in result['tasks'] if t['sectors'] == [2] and t['window_days'] == .25)
        with patch.object(pipeline.additional_search, 'follow_view', return_value={'state': 'complete'}) as follow:
            pipeline.execute(task, extractions, {'tic': '1'})
        args, kwargs = follow.call_args
        self.assertEqual(len(args[0]), 1)
        self.assertEqual(args[0][0]['sector'], 2)
        np.testing.assert_array_equal(args[0][0]['time'], extractions['SPOC'][1]['time'])
        self.assertEqual(kwargs['window_days'], .25)
        self.assertEqual(kwargs['companions'], [])

    def test_parent_mask_preflight_is_identical_to_native_unresolved_result(self):
        extractions, records = fixture()
        result = pipeline.plan(extractions, records, OPTIONS)
        task = next(t for t in result['tasks'] if t['sectors'] == [1])
        task['companions'] = [{**task['seed']['candidate'], 'snr': 50., 'transits': 10}]
        preflight = pipeline.unresolved_mask(task, extractions, {'tic': '1'})
        self.assertEqual(preflight['state'], 'insufficient_unblended_coverage')
        self.assertEqual(preflight, pipeline.execute(task, extractions, {'tic': '1'}))
        task['companions'] = []
        self.assertIsNone(pipeline.unresolved_mask(task, extractions, {'tic': '1'}))

    def test_search_strength_cannot_override_native_gap_or_weak_evidence(self):
        candidate = dict(period_days=5., epoch_btjd=.4, duration_hours=3., snr=500., transits=20)
        self.assertEqual(pipeline.masking_evidence(candidate), [])
        candidate['vetting'] = native_support(3., 20)
        self.assertEqual(pipeline.masking_evidence(candidate), [])
        candidate['vetting'] = native_support()
        candidate['vetting']['checks'].append({'test': 'secondary', 'status': 'concern'})
        self.assertEqual(pipeline.masking_evidence(candidate)[0]['snr'], 40.)
        for check in candidate['vetting']['checks']:
            if check['test'] == 'data_gapped':
                check['status'] = 'concern'
        self.assertEqual(pipeline.masking_evidence(candidate), [])


if __name__ == '__main__':
    unittest.main()
