"""Injected timing recovery, alias ambiguity and retained-input provenance."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from astropy.modeling.models import Trapezoid1D

from app.discovery import joint
from app.discovery.catalog_policy import catalog_class, followup_eligible
from app.discovery.science import phase


def fixture(depth=.008, spans=((1, 1000., 16.), (14, 1351., 16.))):
    period, epoch, duration = 2.73127, 1001.32, .13
    curves, rng = [], np.random.default_rng(198)
    for sector, start, span in spans:
        t = np.arange(start, start + span, 10 / 1440)
        shape = Trapezoid1D.evaluate(phase(t, period, epoch), 1., 0., duration * .6, 1 / (duration * .2))
        curves.append({'time': t, 'flux': 1 - depth * shape + rng.normal(0, .001, len(t)),
                       'error': np.full(len(t), .001), 'sector': sector})
    candidate = dict(rank=1, period_days=period + .001, epoch_btjd=epoch, duration_hours=duration * 24, matches=[])
    return curves, candidate, period, epoch


class JointTests(unittest.TestCase):
    def test_unresolved_catalog_matches_are_eligible_not_confirmed_or_false_positive(self):
        for matches, expected in [([], 'unmatched'), ([{'source': 'TCE', 'disposition': 'Automated signal; not a confirmed planet'}], 'unresolved'),
            ([{'source': 'TOI', 'disposition': 'PC'}], 'unresolved'), ([{'source': 'TOI', 'disposition': 'FP'}], 'rejected'),
            ([{'source': 'CTOI', 'disposition': 'CP'}], 'confirmed'), ([{'source': 'Confirmed'}, {'source': 'TCE'}], 'confirmed')]:
            self.assertEqual(catalog_class(matches), expected)
            self.assertEqual(followup_eligible({'matches': matches}), expected in {'unmatched', 'unresolved'})
            self.assertFalse(followup_eligible({'matches': matches, 'vetting': {'status': 'concern'}}))

    def test_joint_fit_recovers_period_drift_and_propagates_covariance(self):
        curves, candidate, period, epoch = fixture()
        result = joint.refine(curves, candidate, 16)
        best = result['best']
        self.assertEqual(result['status'], 'refined')
        self.assertLess(abs(best['period_days'] - period), 4 * best['period_error_days'])
        self.assertLess(abs(phase(np.array([best['epoch_btjd']]), period, epoch)[0]), 4 * best['epoch_error_days'])
        self.assertLess(best['period_error_days'], .00005)
        self.assertTrue(result['alternatives'])
        cov = np.array(best['epoch_period_covariance'])
        next_time = best['next_after_data']
        v = np.array([1, next_time['cycle']])
        self.assertAlmostEqual(next_time['error_days'] ** 2, v @ cov @ v)
        self.assertGreater(next_time['epoch_btjd'], max(c['time'].max() for c in curves))
        # Near a data gap, alternative periods must be retained in the audit.
        self.assertTrue(all('delta_chi2' in f for f in result['alternatives']))
        with tempfile.TemporaryDirectory() as tmp:
            figure = joint.joint_figure(Path(tmp), {'tic': '123'}, candidate, result, curves)
            self.assertEqual(figure['sha256'], hashlib.sha256((Path(tmp) / figure['file']).read_bytes()).hexdigest())
            self.assertIn('Lightkurve', figure['package'])

    def test_sparse_transits_retain_competing_periods(self):
        period, epoch = 2.73127, 1001.32
        spans = [(index + 1, epoch + cycle * period - .5, 1.) for index, cycle in enumerate([0, 20, 80])]
        curves, candidate, _, _ = fixture(spans=spans)
        result = joint.refine(curves, candidate, 16)
        self.assertEqual(result['status'], 'ambiguous')
        self.assertTrue(any(f['delta_chi2'] <= 9 for f in result['alternatives']))

    def test_noise_and_single_sector_cannot_claim_a_refined_detection(self):
        curves, candidate, _, _ = fixture(depth=0)
        self.assertEqual(joint.refine(curves, candidate, 16)['status'], 'insufficient')
        self.assertEqual(joint.refine(curves[:1], candidate, 16)['status'], 'insufficient')

    def test_input_deduplication_error_scale_and_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            np.savetxt(path / 'curve-123.csv', [[1, 1.1, 1, .001, 1], [2, 1.2, 1, .001, 1]], delimiter=',',
                       header='time_btjd,corrected_normalized,detrended_normalized,flux_error,sector', comments='')
            for sector in (1, 2):
                np.savetxt(path / f'heldout-123-{sector}.csv', [[1, 1, .002]], delimiter=',', header='time_btjd,corrected_normalized,flux_error', comments='')
            snapshot = {p.name: p.read_bytes() for p in path.glob('*.csv')}
            curves, inputs = joint.load_saved(path, {'tic': '123'})
            self.assertEqual([c['sector'] for c in curves], [1, 2])
            np.testing.assert_allclose(curves[0]['error'], [.0011, .0012])
            self.assertEqual(len(inputs), 2)
            json.dumps(inputs, allow_nan=False)
            self.assertEqual(snapshot, {p.name: p.read_bytes() for p in path.glob('*.csv')})
            (path / 'curve-123.csv').write_text('time,flux\n1,1\n')
            self.assertEqual(joint.load_saved(path, {'tic': '123'}), ([], []))

    def test_earlier_signals_are_excluded_without_mutating_retained_cadences(self):
        curves, candidate, _, _ = fixture()
        original = [c['flux'].copy() for c in curves]
        excluded = [{'period_days': 4.8, 'epoch_btjd': 1002., 'duration_hours': 4.}]
        times, *_ = joint.prepare(curves, candidate, excluded=excluded)
        outside_companion = abs(phase(times, 4.8, 1002.)) >= 4 / 24
        protected_target = abs(phase(times, candidate['period_days'], candidate['epoch_btjd'])) < candidate['duration_hours'] / 24
        self.assertTrue(np.all(outside_companion | protected_target))
        for curve, snapshot in zip(curves, original):
            np.testing.assert_array_equal(curve['flux'], snapshot)

    def test_fit_failure_preserves_fixed_prediction_measurements(self):
        result = {'followup': {'sectors': [{'sector': 2}]}}
        with patch('app.discovery.joint.refine_saved', side_effect=ValueError('missing data')), self.assertLogs(level='ERROR'):
            joint.add_joint_report(Path('.'), result)
        self.assertEqual(result['followup']['sectors'], [{'sector': 2}])
        self.assertIn('unavailable', result['followup']['joint']['reason'])
