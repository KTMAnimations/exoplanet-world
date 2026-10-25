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
    def test_shape_reuse_preserves_complete_fit_and_every_optimizer_probe(self):
        # Compare the full solver result, including covariance and future
        # transit prediction, against the original uncached residual formula.
        # Mixed exposures and separated sectors exercise the costly Jacobian
        # probes while retaining the native integration and bounds.
        rng = np.random.default_rng(714)
        labels = np.arange(8)
        times = [np.arange(1000. + 31.7 * i, 1003.5 + 31.7 * i, (10 if i % 2 else 30) / 1440)
                 for i in labels]
        t = np.concatenate(times)
        sectors = np.concatenate([np.full(len(a), i) for i, a in enumerate(times)])
        exposures = {int(i): (10 if i % 2 else 30) / 1440 for i in labels}
        exposure = np.array([exposures[int(i)] for i in sectors])
        period, epoch, duration, ingress = 2.73127, 1001.32, .13, .2
        phases = phase(t, period, epoch)
        shape = np.mean([Trapezoid1D.evaluate(phases + (i / 5 - .4) * exposure, 1., 0.,
                        duration * (1 - 2 * ingress), 1 / (duration * ingress)) for i in range(5)], axis=0)
        f = 1. + sectors * .0001 - (.008 + sectors * .0002) * shape + rng.normal(0, .0003, len(t))
        e = np.full(len(t), .0003)
        snapshots = [a.copy() for a in (t, f, e, sectors)]
        peak = dict(period=period + .00005, duration=duration, transit_time=epoch,
                    depth=.008, edge=False, period_min=period - .001, period_max=period + .001)
        p0 = peak['period']
        epoch0 = epoch + round((np.median(t) - epoch) / p0) * p0
        cycles = max(1., np.ptp(t) / p0)
        n = len(labels)

        def original(q):
            p, ep, width, ramp = p0 + q[1] / cycles, epoch0 + q[0], q[2], q[3]
            phases = phase(t, p, ep)
            shape = np.mean([Trapezoid1D.evaluate(phases + offset, 1., 0., width * (1 - 2 * ramp),
                            1 / (width * ramp)) for offset in [(i / 5 - .4) * exposure for i in range(5)]], axis=0)
            return (np.asarray(q[4+n:])[sectors] - np.asarray(q[4:4+n])[sectors] * shape - f) / e

        solver = joint.least_squares
        with patch.object(joint, 'least_squares', side_effect=lambda _, *a, **kw: solver(original, *a, **kw)):
            reference = joint.fit_peak(t, f, e, sectors, peak, exposures)
        probes, shape_calls = [], []

        def checked_solver(residual, *args, **kwargs):
            def checked(q):
                with patch.object(Trapezoid1D, 'evaluate', wraps=Trapezoid1D.evaluate) as evaluate:
                    actual = residual(q)
                    shape_calls.append(evaluate.call_count)
                np.testing.assert_array_equal(actual, original(q))
                probes.append(q.copy())
                return actual
            return solver(checked, *args, **kwargs)

        with patch.object(joint, 'least_squares', side_effect=checked_solver):
            actual = joint.fit_peak(t, f, e, sectors, peak, exposures)
        self.assertEqual(actual, reference)
        self.assertLess(sum(shape_calls), len(probes) * 5 * .5)
        for value, snapshot in zip((t, f, e, sectors), snapshots):
            np.testing.assert_array_equal(value, snapshot)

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


class GridParityTests(unittest.TestCase):
    def test_real_periodogram_unchanged_when_previous_budget_sufficed(self):
        t = np.linspace(0, 30, 401)
        e = np.full(len(t), .001)
        f = np.ones(len(t))
        f[abs((t - 1 + 1.5) % 3 - 1.5) < .05] -= .01
        candidate = {'period_days': 3., 'epoch_btjd': 1., 'duration_hours': 2.}
        with patch.object(joint, 'MAX_TRIALS', 60000):
            old = joint.period_peaks(t, f, e, candidate, 30.)
        with patch.object(joint, 'MAX_TRIALS', 200000):
            new = joint.period_peaks(t, f, e, candidate, 30.)
        self.assertEqual(old, new)

    def test_large_grid_keeps_exact_spacing_and_duration_templates(self):
        candidate = {'period_days': 1.4883668819828382, 'epoch_btjd': 0., 'duration_hours': 1.}
        t = np.array([0., 2623.633823374752])
        f, e, calls = np.ones(2), np.ones(2), []

        class Model:
            def __init__(self, *args):
                pass

            def power(self, grid, durations, **kwargs):
                calls.append((grid.copy(), durations.copy(), kwargs))

                class Result(dict):
                    @property
                    def power(self):
                        return self['power']

                return Result(period=grid, transit_time=grid * 0, duration=grid * 0 + durations[0],
                              depth=grid * 0 + .01, power=-abs(grid - np.mean(grid)))

        with patch.object(joint, 'BoxLeastSquares', Model), patch.object(joint, 'MAX_TRIALS', 60000):
            with self.assertRaisesRegex(ValueError, 'exceeds this follow-up budget'):
                joint.period_peaks(t, f, e, candidate, 2.5437589515931904)
        original = list(calls)
        calls.clear()
        with patch.object(joint, 'BoxLeastSquares', Model), patch.object(joint, 'MAX_TRIALS', 200000):
            peaks, windows = joint.period_peaks(t, f, e, candidate, 2.5437589515931904)
        self.assertEqual(len(windows), 3)
        self.assertGreater(sum(w['trials'] for w in windows), 60000)
        self.assertTrue(peaks)
        for before, after in zip(original, calls):
            np.testing.assert_array_equal(before[0], after[0])
            np.testing.assert_array_equal(before[1], after[1])
            self.assertEqual(before[2], after[2])
