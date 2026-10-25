"""Benchmark truth isolation, physical injections and honest denominators."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
from astropy.io import fits

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('quality_benchmark_test', ROOT / 'scripts/benchmark-discovery-quality.py')
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


class QualityBenchmarkTests(unittest.TestCase):
    def test_physical_injection_preserves_input_and_planet_size_on_a_giant(self):
        t = np.arange(0., 27., 2 / 1440)
        curve = dict(time=t, flux=np.ones(len(t)), raw=np.ones(len(t)) * 1.01,
                     error=np.full(len(t), .001))
        item = {'star': dict(teff=5000., logg=3.6, radius=3., mass=1.2)}
        case = dict(seed=23, injection_index=7)
        first, truth = benchmark.inject(curve, item, case)
        second, repeated = benchmark.inject(curve, item, case)
        self.assertEqual(truth, repeated)
        np.testing.assert_array_equal(first['flux'], second['flux'])
        np.testing.assert_array_equal(curve['flux'], 1.)
        np.testing.assert_allclose(first['raw'] / curve['raw'], first['flux'])
        self.assertLess(truth['planet_radius_earth'], 14.)
        self.assertLess(truth['radius_ratio'], .05)
        self.assertEqual(truth['injection_geometry_version'], 2)
        self.assertEqual(truth['supersamples'], 7)
        self.assertIs(first['error'], curve['error'])

    def test_missing_stellar_inputs_do_not_create_a_fictional_star(self):
        curve = dict(time=np.arange(100.) * .01, flux=np.ones(100), raw=np.ones(100), error=np.ones(100) * .001)
        with self.assertRaisesRegex(ValueError, 'stellar inputs'):
            benchmark.inject(curve, {'star': {}}, dict(seed=1, injection_index=1))

    def test_header_mass_has_physical_provenance_and_is_never_invented_without_gravity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'input.fits'
            hdu = fits.PrimaryHDU()
            hdu.header['TEFF'] = 5772.
            hdu.header['RADIUS'] = 1.
            hdu.writeto(path)
            self.assertNotIn('mass', benchmark.header_star(path))
            hdu.header['LOGG'] = 4.438
            hdu.writeto(path, overwrite=True)
            star = benchmark.header_star(path)
            self.assertAlmostEqual(star['mass'], 1., delta=.002)
            self.assertIn('not an independent', star['mass_source'])
            self.assertNotIn('mass_error', star)
            self.assertEqual(star['catalog_header_source_sha256'], benchmark.digest(path.read_bytes()))

    def test_search_failure_stays_in_the_eligible_denominator(self):
        truth = {'label': 1}
        row = {'state': 'failed', 'kind': 'catalog', 'tic': '123', 'cpu_seconds': 1.,
               'truths': [truth], 'coverage': [{'common_search_scope': True}], 'scores': []}
        group = benchmark.summarize([row])['groups']['catalogue-positive']
        self.assertEqual(group['eligible'], 1)
        self.assertEqual(group['failed_search'], 1)
        self.assertEqual(group['detected'], 0)

    def test_generation_failure_and_unlabelled_stars_are_not_search_false_negatives_or_negatives(self):
        rows = [{'state': 'failed', 'kind': 'injection', 'tic': '123', 'cpu_seconds': 1.},
                {'state': 'complete', 'kind': 'native', 'tic': '456', 'cpu_seconds': 1.,
                 'candidates': [{'vetting': {'status': 'clear'}}]}]
        output = benchmark.summarize(rows)
        self.assertEqual(output['injection_generation_unavailable'], 1)
        self.assertNotIn('catalogue-negative', output['groups'])
        self.assertNotIn('injected-transit', output['groups'])
        self.assertEqual(output['groups']['native']['flux_clear_hosts'], 1)

    def test_only_execution_receipt_is_removed_from_numerical_parity(self):
        a = {'vetting': {'status': 'clear', 'metrics': {'MES': 8.}, 'ses_mes_execution': 'python'}}
        b = json.loads(json.dumps(a)); b['vetting']['ses_mes_execution'] = 'native'
        self.assertEqual(benchmark.numerical(a), benchmark.numerical(b))
        b['vetting']['metrics']['MES'] += 1e-12
        self.assertNotEqual(benchmark.numerical(a), benchmark.numerical(b))

    def test_same_host_always_has_same_partition(self):
        self.assertEqual(benchmark.partition('123'), benchmark.partition('123'))
        self.assertIn(benchmark.partition('123'), {'development', 'tuning', 'sealed-test'})
        self.assertFalse(benchmark.SEARCH['mask_known'])


if __name__ == '__main__':
    unittest.main()
