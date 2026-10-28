"""Offline benchmark invariants: fixed host splits, truth isolation and strict scoring."""
import importlib.util
import math
import contextlib
import io
import json
from pathlib import Path
import unittest
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('paired_benchmark', ROOT / 'scripts/benchmark-discovery-paired.py')
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


class PairedBenchmarkTests(unittest.TestCase):
    def test_archived_normalized_and_nasa_reference_timing_agree(self):
        normalized = {'period_days': 3., 'epoch_btjd': 100., 'duration_hours': 2.4}
        nasa = {'pl_orbper': 3., 'pl_tranmid': 2457100., 'pl_trandur': 2.4}
        self.assertEqual(benchmark.reference_truth(nasa), normalized)
        self.assertEqual(benchmark.reference_truth(normalized), normalized)
        for invalid in ({**normalized, 'period_days': float('nan')},
                        {**normalized, 'duration_hours': 100.}):
            with self.assertRaises(ValueError):
                benchmark.reference_truth(invalid)

    def test_incomplete_vetting_cannot_be_counted_as_retained(self):
        clear = {'vetting': {'status': 'clear'}}
        concern = {'vetting': {'status': 'concern'}}
        pending = {'vetting': {'status': 'not_evaluated'}}
        self.assertIsNone(benchmark.retained_status([pending]))
        self.assertIsNone(benchmark.retained_status([concern, {}]))
        self.assertFalse(benchmark.retained_status([concern]))
        self.assertFalse(benchmark.retained_status([]))
        self.assertTrue(benchmark.retained_status([pending, clear]))
        vetoed = {**clear, 'covariance_review': {'alert': False}}
        self.assertTrue(benchmark.retained_status([vetoed]))
        self.assertFalse(benchmark.retained_status([vetoed], require_review=True))
        rescued = {**concern, 'covariance_review': {'alert': True}}
        self.assertTrue(benchmark.review_alert(rescued))
        self.assertFalse(benchmark.retained_status([rescued], require_review=True))

    def test_source_hashes_include_nested_review_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); folder = root/'services/worker/app/discovery/covariance'
            folder.mkdir(parents=True)
            model = folder/'frozen_policy.json'; model.write_text('{"threshold":1.5}')
            before = benchmark.source_hashes(root)
            model.write_text('{"threshold":1.6}')
            self.assertNotEqual(before, benchmark.source_hashes(root))
            self.assertIn('services/worker/app/discovery/covariance/frozen_policy.json', before)

    def test_host_split_keeps_every_realization_and_sector_together(self):
        inputs = [dict(id=f'123-{sector}', tic='123', sector=sector, state='ready',
                       partition=benchmark.host_partition('123')) for sector in (1, 37)]
        cases = benchmark.case_plan(inputs)
        self.assertEqual(len(cases), 22)
        self.assertEqual(len({c['partition'] for c in cases}), 1)
        self.assertEqual(len({c['id'] for c in cases}), 22)
        self.assertTrue(all('truth' not in c for c in cases))
        self.assertEqual(cases, benchmark.case_plan(inputs))
        self.assertFalse(benchmark.SEARCH['mask_known'])

    def test_unknown_native_signals_are_not_negative_labels(self):
        inputs = [dict(id='123-1', tic='123', sector=1, state='ready', partition='development')]
        native = next(c for c in benchmark.case_plan(inputs) if c['kind'] == 'native')
        self.assertNotIn('label', native)
        self.assertNotIn('false_positive', native)

    def test_stale_toi_cp_on_canonical_host_is_not_an_extra_positive(self):
        canonical = {'label': 'confirmed', 'source': 'NASA pscomppars'}
        toi = {'label': 'confirmed', 'source': 'NASA TOI'}
        self.assertEqual(benchmark.reference_label(canonical, [canonical, toi]), 'confirmed')
        self.assertEqual(benchmark.reference_label(toi, [canonical, toi]), 'catalog-conflict')
        self.assertEqual(benchmark.reference_label(toi, [toi]), 'confirmed')

    def test_strict_epoch_and_period_rule_is_independent_of_alias(self):
        truth = dict(period_days=3., epoch_btjd=100., duration_hours=2.4)
        t = np.concatenate([100 + i * 3 + np.array([-.01, 0., .01]) for i in range(3)])
        exact = benchmark.grade_signal(dict(period_days=3., epoch_btjd=100.), truth, t)
        self.assertTrue(exact['strict_detection'])
        self.assertEqual(exact['covered_events'], 3)
        self.assertTrue(exact['common_search_scope'])
        alias = benchmark.grade_signal(dict(period_days=1.5, epoch_btjd=100.), truth, t)
        self.assertFalse(alias['strict_detection'])
        self.assertEqual(alias['alias'], .5)
        wrong_epoch = benchmark.grade_signal(dict(period_days=3., epoch_btjd=101.5), truth, t)
        self.assertFalse(wrong_epoch['strict_detection'])

    def test_long_period_with_two_events_remains_in_common_denominator(self):
        truth = dict(period_days=14., epoch_btjd=100., duration_hours=2.4)
        t = np.array([99.99,100.,100.01,113.99,114.,114.01])
        grade = benchmark.grade_signal(dict(period_days=14., epoch_btjd=100.), truth, t)
        self.assertTrue(grade['common_search_scope'])
        single = benchmark.grade_signal(dict(period_days=14., epoch_btjd=100.), truth, t[:3])
        self.assertFalse(single['common_search_scope'])

    def test_injection_precedes_detrending_and_is_reproducible(self):
        t = np.arange(0., 27., 2 / 1440)
        curve = dict(time=t, flux=np.ones(len(t)), raw=np.ones(len(t))*1.02,
                     error=np.full(len(t), .001))
        case = dict(seed=23, injection_index=4)
        a, truth = benchmark.injected_curve(curve, case)
        b, second = benchmark.injected_curve(curve, case)
        self.assertEqual(truth, second)
        np.testing.assert_array_equal(a['flux'], b['flux'])
        self.assertLess(a['flux'].min(), 1.)
        np.testing.assert_allclose(a['raw']/curve['raw'], a['flux'])
        np.testing.assert_array_equal(curve['flux'], 1.)
        self.assertIs(a['error'], curve['error'])
        self.assertEqual(truth['supersamples'], 7)
        duration = truth['period_days'] * 24 / math.pi * math.asin(math.sqrt(
            ((1 + truth['radius_ratio'])**2 - truth['impact_parameter']**2) /
            (truth['a_over_rstar']**2 - truth['impact_parameter']**2)))
        self.assertAlmostEqual(duration, truth['duration_hours'], places=10)
        self.assertEqual(truth['injection_geometry_version'], 2)

    def test_algorithm_error_does_not_remove_eligible_injection(self):
        t = np.arange(0., 27., 2 / 1440)
        curve = dict(time=t, flux=np.ones(len(t)), raw=np.ones(len(t)), error=np.full(len(t), .001),
                     metadata=dict(cadence_seconds=120.))
        def fail(*args, **kwargs):
            raise RuntimeError('deliberate search failure')
        science = SimpleNamespace(load_curve=lambda *a: curve, search=fail, detrend=lambda *a: None,
                                  BoxLeastSquares=SimpleNamespace(power=lambda *a: None))
        truth = dict(period_days=3., epoch_btjd=1., duration_hours=2.4)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'input';source.write_bytes(b'pinned')
            item = dict(path=str(source), sha256=benchmark.sha(b'pinned'), product=dict(provenance_name='SPOC'))
            context = dict(science=science, inputs={'1': item}, search=benchmark.SEARCH, output=Path(tmp), vet=False)
            case = dict(id='1-injection', tic='1', input_id='1', partition='development', kind='injection', seed=1)
            with patch.dict(benchmark._WORKER, context, clear=True), patch.object(benchmark, 'injected_curve', return_value=(curve, truth)):
                record = benchmark.run_case(case)
        self.assertEqual(record['state'], 'failed')
        self.assertTrue(record['common_search_scope'])
        self.assertGreaterEqual(record['covered_events'], 2)
        self.assertEqual(record['truth'], truth)

    def test_comparison_separates_heldout_delta_and_control_candidate_burden(self):
        def record(case, tic, partition, kind, detected, candidates=()):
            return dict(id=case, tic=tic, input_id=tic+'-1', partition=partition, kind=kind,
                strict_detection=detected, common_search_scope=kind=='injection', covered_events=2,
                input_sha256='input', coverage_times_sha256='times', state='complete',
                candidates=list(candidates), truth=dict(period_days=3., duration_hours=2., nominal_depth_ppm=1000.))
        trigger=dict(rank=1, snr=8, transits=2)
        a=[record('d','1','development','injection',False),
           record('s1','2','sealed-test','injection',False),
           record('s2','2','sealed-test','injection',True),
           record('c','2','sealed-test','inverted',False,[trigger]),
           record('n','2','sealed-test','native',False)]
        b=[{**r, 'strict_detection': True} if r['kind']=='injection' else
           {**r, 'candidates':[trigger, {**trigger, 'rank':2}]} if r['kind']=='inverted' else r for r in a]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name,cases in [('a',a),('b',b)]:
                folder=root/name;folder.mkdir()
                (folder/'report.json').write_text(json.dumps(dict(manifest_sha256='manifest',scorer_sha256='scorer',
                    source_sha256={},vet_matched=False,cases=cases,elapsed_seconds=1,cpu_seconds=1,workers=1)))
            destination=root/'comparison.json'
            with contextlib.redirect_stdout(io.StringIO()):
                benchmark.compare(SimpleNamespace(baseline=root/'a',experiment=root/'b',output=destination))
            result=json.loads(destination.read_text())
        sealed=result['recovery_by_partition']['sealed-test']
        self.assertEqual(sealed['eligible'],2)
        self.assertEqual(sealed['host_cluster_bootstrap_95pct'],[.5,.5])
        self.assertEqual(result['losses'],[])
        control=result['paired_control_deltas']['inverted']['sealed-test']
        self.assertEqual(control['trigger_rate_delta'],0)
        self.assertEqual(control['trigger_candidates_per_curve_delta'],1)
        self.assertIsNone(result['counts']['experiment']['sealed-test']['retained'])
        self.assertIn('Unknown real signals',result['structured_controls']['experiment']['native']['interpretation'])
