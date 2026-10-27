"""Prevent native-only benchmark counts being mistaken for current review."""
import copy
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/worker'))
spec = importlib.util.spec_from_file_location('catalog_benchmark', Path(__file__).with_name('benchmark-discovery-catalog.py'))
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)
from app.discovery.covariance.policy import VERSION


class ReviewEndpointTests(unittest.TestCase):
    def candidate(self, status='clear', alert=None):
        c = {'rank': 1, 'matches': [], 'vetting': {'status': status}}
        if alert is not None:
            c['covariance_review'] = {'version': VERSION, 'alert': alert}
        return c

    def retained(self, c, mode):
        return benchmark.retained_for_review({'candidates': [c]}, c, mode)

    def test_current_policy_honors_negative_model_decision(self):
        c = self.candidate(alert=False)
        self.assertTrue(self.retained(c, 'native'))
        self.assertFalse(self.retained(c, 'current-survey'))

    def test_current_policy_includes_model_promotion(self):
        c = self.candidate('concern', alert=True)
        self.assertFalse(self.retained(c, 'native'))
        self.assertTrue(self.retained(c, 'current-survey'))

    def test_missing_checks_do_not_implicitly_become_review_alerts(self):
        c = self.candidate('not_evaluated')
        self.assertTrue(self.retained(c, 'native'))
        self.assertFalse(self.retained(c, 'current-survey'))

    def test_native_mode_does_not_run_covariance(self):
        with patch('app.discovery.covariance.pipeline.apply') as apply:
            benchmark.apply_review_policy({}, [], {}, 'native')
        apply.assert_not_called()

    def test_current_mode_runs_qualified_shared_survey_context(self):
        options = {**benchmark.SEARCH, 'star': {'radius': 1.}}
        before = copy.deepcopy(options)
        result, curves = {}, [{}]
        with patch('app.discovery.covariance.pipeline.apply') as apply:
            benchmark.apply_review_policy(result, curves, options, 'current-survey')
        apply.assert_called_once_with(result, curves, {**options, 'survey': True, 'shared': True})
        self.assertEqual(options, before)

    def test_unknown_policy_cannot_silently_fall_back(self):
        with self.assertRaises(ValueError):
            benchmark.apply_review_policy({}, [], {}, 'typo')
        with self.assertRaises(ValueError):
            self.retained(self.candidate(), 'typo')

    def test_host_runner_applies_policy_before_scoring_and_records_coverage(self):
        import numpy as np
        c = {**self.candidate(), 'period_days': 1., 'epoch_btjd': 1., 'duration_hours': 1.}
        curve = {'time': np.array([1., 2., 3.]), 'metadata': {'pipeline': 'SPOC'}}
        result = {'csv_data': [[1., 1.], [2., 1.], [3., 1.]], 'columns': ['time_btjd', 'flux'],
                  'candidates': [c], 'searched_period_days': [.5, 15.]}
        host = {'tic': '123', 'selected_sectors': [76], 'star': {}, 'products': [{}],
                'references': [{'toi': 'fixture', 'tfopwg_disp': 'CP', 'pl_orbper': 1.,
                                'pl_tranmid': 2457001., 'pl_trandurh': 1.}]}
        stages = []
        def vet(*args, **kwargs):
            stages.append('vet')
        def apply(data, curves, request):
            self.assertEqual(stages, ['vet'])
            stages.append('review')
            data['candidates'][0]['covariance_review'] = {'version': VERSION, 'alert': False}
            data['covariance_review'] = {'state': 'complete', 'version': VERSION}
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(benchmark, '_REVIEW_POLICY', 'current-survey'), \
                patch.object(benchmark, 'start_budget'), patch.object(benchmark, 'stop_budget'), \
                patch.object(benchmark, 'download', return_value={'path': 'fixture', 'product': {}}), \
                patch('app.discovery.science.load_curve', return_value=curve), \
                patch('app.discovery.science.search', return_value=result), \
                patch('app.discovery.reports.build_reports', side_effect=vet), \
                patch('app.discovery.covariance.pipeline.apply', side_effect=apply):
            record = benchmark.run_host(host, folder)
        self.assertEqual(record['state'], 'complete', record.get('error'))
        self.assertEqual(stages, ['vet', 'review'])
        self.assertEqual(record['covariance_review']['state'], 'complete')
        self.assertTrue(record['scores'][0]['recovered'])
        self.assertFalse(record['scores'][0]['retained_for_review'])
        self.assertEqual(record['review_alert_ranks'], [])
        self.assertEqual(record['scores'][0]['alias_review_ranks'], [])
        self.assertIn('review_seconds', record)


if __name__ == '__main__':
    unittest.main()
