"""Truth isolation and independent original/fitted measurements in branch comparisons."""
import copy
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('branch_benchmark_test', ROOT / 'scripts/benchmark-discovery-branch.py')
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


class BranchBenchmarkTests(unittest.TestCase):
    def test_truth_and_catalogue_timing_are_not_forwarded_to_the_pipeline(self):
        case = dict(tic='123', partition='sealed-test', references=[dict(period_days=3., label=1)])
        item = dict(sector=9, star={'radius': 1.}, stellar_source='Exact FITS',
                    product={'provenance_name': 'SPOC'}, references=case['references'])
        search = dict(period_min=.5, period_max=15., trend_days=2., mask_known=False)
        blind = benchmark.blind_manifest(case, item, Path('/prepared'), search)
        self.assertNotIn('references', blind)
        self.assertEqual(blind['options'], search)
        self.assertEqual(blind['reference_sectors'], [9])
        self.assertEqual(blind['star'], {'radius': 1.})
        blind['options']['period_max'] = 12.
        blind['star']['radius'] = 2.
        self.assertEqual(search['period_max'], 15.)
        self.assertEqual(item['star']['radius'], 1.)
        with self.assertRaisesRegex(ValueError, 'blind search'):
            benchmark.blind_manifest(case, item, Path('/prepared'), {**search, 'planet_period': 3.})
        with self.assertRaisesRegex(ValueError, 'blind search'):
            benchmark.blind_manifest(case, item, Path('/prepared'), {**search, 'mask_known': True})

    def test_fitted_vetting_stays_a_separate_whole_assessment(self):
        original = dict(rank=1, period_days=3., epoch_btjd=100., duration_hours=2.,
                        vetting={'status': 'concern', 'checks': [{'test': 'weak', 'status': 'concern'}]})
        fitted = dict(original_rank=1, state='evaluated',
                      fitted_ephemeris=dict(period_days=3.001, epoch_btjd=100.01, duration_hours=2.2),
                      vetting={'status': 'concern', 'checks': [{'test': 'secondary', 'status': 'concern'}]})
        method = dict(profile='original', result={'candidates': [original], 'fitted_flux_vetting': [fitted]})
        before = copy.deepcopy(method)
        candidates = benchmark.method_hypotheses(method)
        self.assertEqual(method, before)
        self.assertEqual(len(candidates), 2)
        self.assertEqual(candidates[0]['vetting'], original['vetting'])
        self.assertEqual(candidates[1]['vetting'], fitted['vetting'])
        self.assertEqual(candidates[1]['period_days'], 3.001)
        self.assertEqual(candidates[1]['original_rank'], 1)
        self.assertEqual(candidates[1]['method'], 'original-fitted')
        self.assertEqual({c['vetting']['status'] for c in candidates}, {'concern'})

    def test_unavailable_fit_or_method_does_not_create_a_detection(self):
        self.assertEqual(benchmark.method_hypotheses({'profile': 'fixed-sho', 'state': 'failed'}), [])
        method = dict(profile='original', result=dict(candidates=[{'rank': 1}],
                      fitted_flux_vetting=[{'state': 'not_evaluated', 'original_rank': 1}]))
        self.assertEqual(len(benchmark.method_hypotheses(method)), 1)


if __name__ == '__main__':
    unittest.main()
