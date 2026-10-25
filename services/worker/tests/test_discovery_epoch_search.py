import copy
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from astropy.timeseries import BoxLeastSquares

from app.discovery import alias_search, epoch_bls, epoch_search
from app.discovery.science import phase


class EpochSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.env = patch.dict('os.environ', {'EXOPLANET_WORLD_WORK_ROOT': cls.temp.name})
        cls.env.start()
        epoch_bls.kernel.cache_clear()

    @classmethod
    def tearDownClass(cls):
        epoch_bls.kernel.cache_clear()
        cls.env.stop()
        cls.temp.cleanup()

    def fixture(self):
        rng = np.random.default_rng(768)
        t = np.sort(rng.uniform(2600, 2720, 2000))
        return t, rng.normal(1., .001, len(t)), rng.uniform(.0005, .002, len(t))

    def test_unrestricted_window_matches_every_native_field_exactly(self):
        t, f, e = self.fixture()
        for data in (f, np.ones(len(f))):
            for oversample in (10, 20):
                periods = np.r_[np.linspace(.5, 12, 113), 1., 2., 4.]
                expected = BoxLeastSquares(t, data, e).power(periods, [.02, .05, .1],
                    objective='likelihood', oversample=oversample)
                actual = epoch_bls.power(t, data, e, periods, [.02, .05, .1], [2700.], 6.,
                                         oversample=oversample)
                for key in expected:
                    if key == 'objective':
                        self.assertEqual(actual[key], expected[key])
                    else:
                        np.testing.assert_array_equal(actual[key], expected[key], err_msg=key)

    def test_constraining_to_native_winner_keeps_identical_statistics(self):
        t, f, e = self.fixture()
        model = BoxLeastSquares(t, f, e)
        for period in (.53, 2.138, 10.71):
            expected = model.power([period], [.02, .05, .1], objective='likelihood', oversample=20)
            actual = epoch_bls.power(t, f, e, [period], [.02, .05, .1],
                                     [expected.transit_time[0]], .003)
            for key in ('power', 'depth', 'depth_err', 'duration', 'transit_time', 'depth_snr'):
                np.testing.assert_array_equal(actual[key], expected[key], err_msg=key)

    def test_displaced_transit_is_retained_alongside_stronger_unrelated_phase(self):
        rng = np.random.default_rng(785)
        t = np.arange(0., 20., 5 / 1440)
        period, epoch, width = 2., .61, .05
        e = np.full(len(t), .0003)
        f = 1 + rng.normal(0, e)
        f[abs(phase(t, period, epoch)) < width / 2] -= .002
        f[abs(phase(t, period, 1.4)) < width / 2] -= .01
        original = BoxLeastSquares(t, f, e).power([period], [width], objective='likelihood', oversample=20)
        constrained = epoch_bls.power(t, f, e, [period], [width], [epoch], width)
        self.assertLess(abs(phase(original.transit_time, period, 1.4)[0]), width)
        self.assertLess(abs(phase(constrained.transit_time, period, epoch)[0]), width / 4)
        self.assertGreater(original.power[0], constrained.power[0])
        stats = BoxLeastSquares(t, f, e).compute_stats(period, constrained.duration[0], constrained.transit_time[0])
        np.testing.assert_allclose([constrained.depth[0], constrained.depth_err[0]], stats['depth'], rtol=1e-10)

    def test_phase_wrap_negative_epoch_and_multiple_alignments(self):
        rng = np.random.default_rng(64)
        t = np.arange(100., 124., .005)
        e = np.full(len(t), .0005)
        f = 1 + rng.normal(0, e)
        f[abs(phase(t, 3., 103.99)) < .02] -= .005
        result = epoch_bls.power(t, f, e, [3.], [.04], [100.01, 100.99], .03)
        self.assertLess(abs(phase(result.transit_time, 3., 103.99)[0]), .01)
        equivalent = epoch_bls.power(t, f, e, [3.], [.04], [-19.99, -19.01], .03)
        for key in ('power', 'depth', 'duration', 'transit_time'):
            np.testing.assert_array_equal(result[key], equivalent[key])

    def test_all_rational_alias_alignments_use_only_measured_timing(self):
        seed = dict(period_days=2.5, epoch_btjd=11., duration_hours=1.)
        for factor, count in ((.2, 1), (1/3, 1), (2/3, 2), (1., 1), (1.5, 3), (2., 2), (5., 5)):
            with self.subTest(factor=factor):
                self.assertEqual(epoch_search.anchors(seed, seed['period_days'] * factor),
                                 [11. + j * 2.5 for j in range(count)])
        contaminated = {**seed, 'matches': [{'period': 99., 'epoch': 33.}], 'label': 'planet'}
        self.assertEqual(epoch_search.anchors(seed, 5.), epoch_search.anchors(contaminated, 5.))

    def test_alias_search_preserves_resolution_and_records_every_band(self):
        t = np.arange(0., 10., .01)
        seed = dict(period_days=2., epoch_btjd=.6, duration_hours=1.)
        e = np.full(len(t), .001)
        f = np.ones(len(t))
        f[abs(phase(t, 2., .6)) < .02] -= .01
        checkpoints = []
        peaks, bands = epoch_search.period_peaks(t, f, e, seed, 10.,
            checkpoint=lambda p, b: checkpoints.append(copy.deepcopy((p, b))))
        plan = alias_search.search_plan(seed, 10., np.ptp(t))
        self.assertEqual(len(checkpoints), len(plan))
        self.assertEqual([{k: b[k] for k in p} for b, p in zip(bands, plan)], plan)
        self.assertEqual(sorted(checkpoints[-1][0], key=lambda p: p['power'], reverse=True), peaks)
        self.assertTrue(any(abs(p['period'] - 2.) < .001 and
                            abs(phase(np.array([p['transit_time']]), 2., .6)[0]) < .02 for p in peaks))

    def test_missing_phase_coverage_is_explicit_not_uninitialized_evidence(self):
        t = np.arange(0., .1, .001)
        result = epoch_bls.power(t, np.ones(len(t)), np.ones(len(t)), [2.], [.02], [1.], .01)
        self.assertEqual(result.power[0], -np.inf)
        self.assertTrue(np.isnan(result.depth[0]))

    def test_cap_preflight_and_unsupported_inputs_do_not_silently_change_search(self):
        seed = dict(period_days=3., epoch_btjd=1., duration_hours=6.)
        with patch.object(epoch_bls, 'power') as power:
            with self.assertRaisesRegex(ValueError, 'trial budget'):
                epoch_search.period_peaks(np.array([0., 2600.]), np.ones(2), np.ones(2), seed, 2.)
        power.assert_not_called()
        t, f, e = self.fixture()
        for changes in ({'anchors': list(range(6))}, {'half_window': 0}, {'e': np.zeros(len(e))},
                        {'t': t[::-1]}, {'durations': [.0]}):
            arguments = dict(t=t, f=f, e=e, periods=[2.], durations=[.1], anchors=[2700.], half_window=.1)
            arguments.update(changes)
            with self.subTest(changes=list(changes)), self.assertRaises(ValueError):
                epoch_bls.power(**arguments)


if __name__ == '__main__':
    unittest.main()
