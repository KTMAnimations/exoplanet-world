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

    def test_restored_catalog_moves_recovered_signal_out_of_novel_shortlist(self):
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
            self.assertEqual(summary['groups_with_catalog_restored'][0]['group'], 'reported')
            # A different peak passing flux checks cannot count as this planet.
            candidate['period_days'] = 1.9
            (directory / 'result-123.json').write_text(json.dumps(result))
            missed = benchmark.summarize_case(directory, '123', [truth])['planets'][0]
            self.assertFalse(missed['recovered'])
            self.assertIsNone(missed['group'])
            self.assertIsNone(missed['rank'])
