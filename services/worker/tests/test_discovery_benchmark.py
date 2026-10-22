"""The blind-test scorer must not turn aliases or coincident periods into recovery."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('discovery_benchmark', ROOT / 'scripts' / 'benchmark-discovery.py')
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


class BenchmarkScoringTests(unittest.TestCase):
    truth = {'pl_orbper': 3.2, 'pl_tranmid': 2458000.5, 'pl_trandur': 2.4}

    def test_requires_both_period_and_epoch_agreement(self):
        same = {'period_days': 3.2001, 'epoch_bjd_tdb': 2458000.5 + 3.2 * 500 + .01}
        self.assertTrue(benchmark.grade_candidate(same, self.truth)['recovered'])
        wrong_phase = {**same, 'epoch_bjd_tdb': same['epoch_bjd_tdb'] + 1.6}
        grade = benchmark.grade_candidate(wrong_phase, self.truth)
        self.assertTrue(grade['period_recovered'])
        self.assertFalse(grade['recovered'])

    def test_aliases_are_not_exact_recoveries(self):
        for ratio in (.5, 2):
            result = benchmark.grade_candidate({'period_days': 3.2 * ratio, 'epoch_bjd_tdb': 2458000.5}, self.truth)
            self.assertEqual(result['alias'], ratio)
            self.assertFalse(result['recovered'])

    def test_missing_ephemeris_cannot_pass(self):
        result = benchmark.grade_candidate({'period_days': 3.2, 'epoch_bjd_tdb': 2458000.5}, {**self.truth, 'pl_tranmid': None})
        self.assertFalse(result['recovered'])
        self.assertIsNone(result['epoch_offset_hours'])

    def test_blinding_does_not_leak_ephemerides(self):
        known = benchmark.blinded_catalog('123', [1])
        self.assertEqual(known['signals'], [])
        self.assertTrue(known['benchmark_only'])
        self.assertIn('LOCAL BLIND TEST', known['checks'][0]['source'])
        self.assertFalse(benchmark.SEARCH['mask_known'])
        signals, check = benchmark.blinded_tce('123', [1])
        self.assertEqual(signals, [])
        self.assertIn('LOCAL BLIND TEST', check['source'])

    def test_orchestration_blinds_post_vetting_catalog_too(self):
        from app.discovery import process
        def probe(directory):
            self.assertEqual(process.known_signals('123', None)['signals'], [])
            signals, check = process.tce_signals('123', [1])
            self.assertEqual(signals, [])
            self.assertIn('LOCAL BLIND TEST', check['source'])
        with tempfile.TemporaryDirectory() as tmp, patch.object(process, 'main', side_effect=probe):
            benchmark.run_case(Path(tmp) / 'case', '123', 1, None)

    def test_local_configuration_experiment_does_not_change_production_defaults(self):
        from app.discovery import process
        with tempfile.TemporaryDirectory() as tmp, patch.object(process, 'main'):
            folder = Path(tmp) / 'case'
            benchmark.run_case(folder, '123', 4, None, {**benchmark.SEARCH, 'trend_days': .5})
            request = json.loads((folder / 'job.json').read_text())
        self.assertEqual(request['trend_days'], .5)
        self.assertEqual(benchmark.SEARCH['trend_days'], 2)
        self.assertNotIn('pl_orbper', request)
        self.assertNotIn('label', request)

    def test_deferred_followup_is_executed_once_without_live_queue(self):
        from app.discovery import followup, joint
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            result_path = directory / 'result-123.json'
            result_path.write_text(json.dumps({'tic': '123', 'followup': {'status': 'pending'}}))
            def measure(folder, result):
                self.assertEqual(folder, directory)
                result['followup'] = {'status': 'measured', 'sectors': [{'sector': 2}]}
            with patch.object(followup, 'check_other_sectors', side_effect=measure) as measured, patch.object(joint, 'add_joint_report') as refined:
                benchmark.finish_deferred_followup(directory, '123')
                benchmark.finish_deferred_followup(directory, '123')
            measured.assert_called_once()
            refined.assert_called_once()
            saved = json.loads(result_path.read_text())
            self.assertEqual(saved['benchmark_stages']['additional_sector_and_joint']['status'], 'measured')
            self.assertEqual(saved['benchmark_stages']['source_attribution'], 'not_evaluated')

    def test_deferred_failure_preserves_original_evidence(self):
        from app.discovery import followup
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            result_path = directory / 'result-123.json'
            result_path.write_text(json.dumps({'tic': '123', 'candidates': [{'rank': 1}], 'followup': {'status': 'pending'}}))
            with patch.object(followup, 'check_other_sectors', side_effect=ValueError('unavailable input')):
                benchmark.finish_deferred_followup(directory, '123')
            saved = json.loads(result_path.read_text())
            self.assertEqual(saved['candidates'], [{'rank': 1}])
            self.assertEqual(saved['followup']['status'], 'unavailable')
            self.assertIn('ValueError', saved['benchmark_followup_error'])

    def test_restored_catalog_requires_timing_evidence_before_claiming_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            candidate = {'rank': 1, 'period_days': 3.2, 'epoch_bjd_tdb': 2458000.5,
                         'depth_ppm': 1000, 'snr': 20, 'transits': 5, 'matches': [],
                         'vetting': {'status': 'clear', 'checks': []}}
            result = {'tic': '123', 'candidates': [candidate], 'known': benchmark.blinded_catalog('123', [1]),
                      'cadences': 1000, 'products': [], 'searched_period_days': [.5, 15]}
            (directory / 'result-123.json').write_text(json.dumps(result))
            truth = {**self.truth, 'pl_name': 'Test planet'}
            summary = benchmark.summarize_case(directory, '123', [truth])
            self.assertTrue(summary['planets'][0]['recovered'])
            self.assertEqual(summary['planets'][0]['group'], 'shortlist')
            endpoints = summary['planets'][0]['endpoints']
            self.assertTrue(endpoints['strict_detection'])
            self.assertTrue(endpoints['retained'])
            self.assertTrue(endpoints['flux_passed'])
            self.assertEqual(endpoints['source_attribution'], 'not_evaluated')
            self.assertEqual(endpoints['novelty'], 'not_evaluated_catalog_blinded')
            self.assertEqual(summary['groups_with_catalog_restored'][0]['group'], 'incomplete')
            # A different peak passing flux checks cannot count as this planet.
            candidate['period_days'] = 1.9
            (directory / 'result-123.json').write_text(json.dumps(result))
            missed = benchmark.summarize_case(directory, '123', [truth])['planets'][0]
            self.assertFalse(missed['recovered'])
            self.assertIsNone(missed['group'])
            self.assertIsNone(missed['rank'])
