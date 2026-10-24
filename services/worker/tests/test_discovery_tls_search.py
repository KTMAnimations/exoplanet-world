import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from app.discovery import tls_search


def photons():
    t = np.arange(0, 20, .01)
    return np.column_stack([t, np.ones((len(t), 3)), np.linspace(.0003, .0008, len(t)),
                            np.ones((len(t), 2))])


class TlsSearchTests(unittest.TestCase):
    def test_measured_errors_and_inputs_preserved_and_weak_proposals_retained(self):
        rows = photons(); original = rows.copy(); calls = []
        def create(t, f, e, **kwargs):
            calls.append((t.copy(), f.copy(), e.copy()))
            result = SimpleNamespace(period=3., T0=1., duration=.1, depth=.999,
                model_folded_model=np.array([1, .999, .999, 1]),
                model_folded_phase=np.array([.48, .49, .51, .52]),
                snr=3., SDE=4., distinct_transit_count=6)
            return SimpleNamespace(power=lambda **kw: result)
        engine = SimpleNamespace(transitleastsquares=create,
                                 transit_mask=lambda t, p, d, e: abs((t-e+p/2)%p-p/2) < d/2)
        with patch.object(tls_search, 'dependency', return_value=engine), patch.object(tls_search, 'parameters', return_value={}):
            result = tls_search.search(rows, {}, {'period_min': .5, 'period_max': 15}, max_signals=2)
        np.testing.assert_array_equal(rows, original)
        np.testing.assert_array_equal(calls[0][2], original[:, 4])
        self.assertEqual(len(result['candidates']), 2)
        self.assertFalse(result['candidates'][0]['search_supported'])
        self.assertLess(len(calls[1][0]), len(calls[0][0]))

    def test_no_fit_does_not_fabricate_candidate(self):
        engine = SimpleNamespace(transitleastsquares=lambda *a, **kw: SimpleNamespace(
            power=lambda **kw: SimpleNamespace(period=np.nan, T0=0, duration=np.nan)))
        with patch.object(tls_search, 'dependency', return_value=engine), patch.object(tls_search, 'parameters', return_value={}):
            result = tls_search.search(photons(), {}, {'period_min': .5, 'period_max': 15})
        self.assertEqual(result['candidates'], [])
        self.assertEqual(result['iterations'][0]['state'], 'no_fit')

    def test_missing_star_and_invalid_photons_are_explicit(self):
        with patch.object(tls_search, 'parameters', return_value=None):
            result = tls_search.search(photons(), {}, {'period_min': .5, 'period_max': 15})
        self.assertEqual(result['state'], 'not_evaluated')
        rows = photons(); rows[3, 4] = 0
        with self.assertRaisesRegex(ValueError, 'valid included cadences'):
            tls_search.search(rows, {}, {'period_min': .5, 'period_max': 15})

    def test_declared_range_backend_and_missing_uncertainties(self):
        star = dict(teff=5000, logg=4.5, radius=.9, mass=.8)
        with patch('app.discovery.reports.stellar_inputs', return_value={'u1': .2, 'u2': .3}):
            p = tls_search.parameters(star, {'period_min': .5, 'period_max': 15})
        self.assertEqual(p['backend'], 'fused')
        self.assertNotIn('R_star_min', p)
        with self.assertRaises(ValueError):
            tls_search.parameters(star, {'period_min': .5, 'period_max': 15, 'expected_period': 3})
        with self.assertRaises(ValueError):
            tls_search.parameters(star, {'period_min': .5, 'period_max': 15}, backend='approximate')


if __name__ == '__main__':
    unittest.main()
