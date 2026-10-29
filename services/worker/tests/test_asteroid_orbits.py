"""Independent JPL controls; no network, discovery labels or image-accuracy claim."""
import copy
import json
import math
import unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
from scipy.integrate import solve_ivp
from app.asteroids import orbits as od

FIXTURES = Path(__file__).parent / 'fixtures' / 'asteroid-orbits'


class AsteroidOrbitTests(unittest.TestCase):
    def fixture(self, name='ceres'):
        return json.loads((FIXTURES / f'{name}.json').read_text())

    def test_independent_jpl_astrometry_recovers_reference_elements(self):
        # Fixed before running the four controls. This is a small numerical
        # regression set, not a survey of orbit-recovery completeness.
        for name in ['ceres', 'vesta', 'pallas', 'eros']:
            with self.subTest(name=name):
                data = self.fixture(name); result = od.solve(data['specification'])
                self.assertEqual(result['status'], 'preliminary', result)
                reference, actual = data['reference'], result['elements']
                self.assertAlmostEqual(result['epoch_jd_tdb'], reference['epoch_jd_tdb'], places=8)
                self.assertLess(abs(actual['a_au']/reference['a_au']-1), .005)
                self.assertLess(abs(actual['e']-reference['e']), .003)
                for key, tolerance in [('i_deg', .03), ('node_deg', .1), ('perihelion_deg', .3), ('mean_anomaly_deg', .3)]:
                    self.assertLess(abs((actual[key]-reference[key]+180) % 360-180), tolerance)
                self.assertLess(result['withheld_night_max_arcsec'], 1.5)
                self.assertGreater(result['formal_element_sigma']['a_au'], 0)
                self.assertTrue(np.isfinite(result['state_icrs_au_au_day']).all())

    def test_noise_and_false_association_controls(self):
        for name in ['ceres', 'vesta', 'pallas', 'eros']:
            with self.subTest(name=name):
                spec = self.fixture(name)['specification']; noisy = copy.deepcopy(spec)
                rng = np.random.default_rng(144)
                for o in noisy['observations']:
                    o['ra'] += rng.normal(0, .3)/3600/np.cos(np.deg2rad(o['dec']))
                    o['dec'] += rng.normal(0, .3)/3600
                result = od.solve(noisy)
                self.assertEqual(result['status'], 'preliminary', result)
                self.assertLess(result['withheld_night_max_arcsec'], 1.5)
                for o in spec['observations'][-2:]: o['ra'] += 30/3600
                rejected = od.solve(spec)
                self.assertEqual(rejected['status'], 'failed_validation', rejected)
                self.assertIsNone(rejected['elements'])

    def test_one_night_never_publishes_six_elements(self):
        spec = self.fixture()['specification']
        for i, o in enumerate(spec['observations']): o['mjd_utc'] = spec['observations'][0]['mjd_utc'] + i/1440
        result = od.solve(spec)
        self.assertEqual(result['status'], 'needs_more_nights')
        self.assertEqual(result['nights'], 1)
        self.assertIsNone(result['elements'])

    def test_bad_inputs_never_become_an_orbit(self):
        base = self.fixture()['specification']
        variants = []
        for key, value in [('coordinate_frame', 'apparent'), ('time_scale', 'TDB'), ('observatory', '500')]:
            item = copy.deepcopy(base); item[key] = value; variants.append(item)
        for key, value in [('mjd_utc', 0), ('ra', -1), ('dec', 90), ('uncertainty_arcsec', 0), ('uncertainty_arcsec', None)]:
            item = copy.deepcopy(base); item['observations'][0][key] = value; variants.append(item)
        item = copy.deepcopy(base); item['observations'][1]['mjd_utc'] = item['observations'][0]['mjd_utc']; variants.append(item)
        item = copy.deepcopy(base); del item['observations'][0]['uncertainty_arcsec']; variants.append(item)
        for spec in variants:
            result = od.solve(spec)
            self.assertEqual(result['status'], 'unavailable', result)
            self.assertIsNone(result['elements'])

    def test_ambiguous_roots_are_not_silently_chosen(self):
        spec = self.fixture()['specification']
        with patch.object(od, 'fit', return_value=[{'chi2': 1}, {'chi2': 2}]):
            result = od.solve(spec)
        self.assertEqual(result['status'], 'ambiguous')
        self.assertIsNone(result['elements'])

    def test_propagation_matches_independent_numerical_integration(self):
        # Both elliptic and hyperbolic states, forward and backward in time.
        for state in [np.array([1.1, .4, .2, -.004, .014, .003]), np.array([1., .3, .1, -.005, .03, .002])]:
            def derivative(t, s): return np.r_[s[3:], -od.MU*s[:3]/np.linalg.norm(s[:3])**3]
            for days in [-30., 30.]:
                ref = solve_ivp(derivative, (0, days), state, rtol=1e-12, atol=1e-14).y[:3, -1]
                np.testing.assert_allclose(od.propagate(state, [days])[0], ref, atol=1e-10, rtol=0)

    def test_both_vectors_rotate_and_circular_angles_are_undefined(self):
        state = np.r_[od.ROTATE.T @ [1., 0, 0], od.ROTATE.T @ [0, math.sqrt(od.MU), 0]]
        e = od.elements(state)
        self.assertAlmostEqual(e['a_au'], 1, places=12)
        self.assertAlmostEqual(e['e'], 0, places=12)
        self.assertAlmostEqual(e['i_deg'], 0, places=6)
        self.assertIsNone(e['node_deg']); self.assertIsNone(e['perihelion_deg']); self.assertIsNone(e['mean_anomaly_deg'])

    def test_json_is_reproducible_finite_and_time_order_independent(self):
        spec = self.fixture()['specification']
        first = json.loads(od.solve_json(json.dumps(spec)))
        spec['observations'].reverse()
        second = od.solve(spec)
        self.assertEqual(first['elements'], second['elements'])
        self.assertNotEqual(first['input_sha256'], second['input_sha256'])
        self.assertEqual(len(first['input_sha256']), 64)


if __name__ == '__main__': unittest.main()
