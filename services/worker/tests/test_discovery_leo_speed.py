import unittest
import shutil
import os
import tempfile
from unittest.mock import patch
import numpy as np
from leo_vetter.main import TCELightCurve
from app.discovery.leo_ses import DiscoveryLightCurve, UPSTREAM_MATCHES, _chronological_indices
from app.discovery.reports import threshold_audit


class IdenticalVetting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.discovery.leo_native import kernel
        cls.directory = tempfile.TemporaryDirectory()
        cls.environment = patch.dict(os.environ, EXOPLANET_WORLD_WORK_ROOT=cls.directory.name)
        cls.environment.start()
        kernel.cache_clear()

    @classmethod
    def tearDownClass(cls):
        from app.discovery.leo_native import kernel
        kernel.cache_clear()
        cls.environment.stop()
        cls.directory.cleanup()

    @unittest.skipUnless(shutil.which('cc'), 'A native compiler is optional')
    def test_qualified_native_executor_preserves_every_upstream_metric(self):
        from app.discovery.leo_native import kernel
        if np.__version__ != '1.26.4':
            self.skipTest('The native executor is qualified only for pinned NumPy')
        self.assertIsNotNone(kernel(), 'Pinned runtime must pass the native arithmetic qualification')
        rng = np.random.default_rng(16409)
        t = np.sort(np.r_[rng.uniform(0, 27, 12000), np.arange(300) * .125])
        f = 1 + rng.normal(0, .001, len(t))
        f[abs((t - .125 + .75) % 1.5 - .75) < .04] -= .003
        e = rng.uniform(.0008, .0012, len(t))
        a = TCELightCurve(123, t, f.copy(), f, e, 1.5, .125, .08)
        b = DiscoveryLightCurve(123, t, f.copy(), f, e, 1.5, .125, .08)
        with np.errstate(all='ignore'):
            a.get_SES_MES(); b.get_SES_MES()
        self.assertEqual(b.ses_mes_execution, 'equivalent-native-windows-v1')
        for attribute in ['SES_series', 'dep_series', 'err_series', 'MES_series', 'sig_w', 'sig_r', 'err']:
            np.testing.assert_array_equal(getattr(a, attribute), getattr(b, attribute))
        self.assertEqual(threshold_audit(a.metrics), threshold_audit(b.metrics))

    def test_unavailable_native_kernel_preserves_numpy_execution(self):
        t = np.arange(1000, dtype=float) * .01
        rng = np.random.default_rng(109)
        f = 1 + rng.normal(0, .001, len(t)); e = np.full(len(t), .001)
        a = TCELightCurve(123, t, f, f, e, 1., 0., .1)
        b = DiscoveryLightCurve(123, t, f, f, e, 1., 0., .1)
        with np.errstate(all='ignore'), patch('app.discovery.leo_native.kernel', return_value=None):
            a.get_SES_MES(); b.get_SES_MES()
        self.assertEqual(b.ses_mes_execution, 'equivalent-window-reuse-v2')
        for key in ['SES_series', 'dep_series', 'MES_series', 'err_series']:
            np.testing.assert_array_equal(getattr(a, key), getattr(b, key))

    def test_phase_window_indices_match_upstream_at_wraps_ties_and_sparse_boundaries(self):
        rng = np.random.default_rng(371)
        for size in [31, 500, 6000]:
            phase = np.concatenate((rng.random(size), np.tile([0., .125, .25, .5, .75, .875], 12)))
            order = np.argsort(phase)
            ordered = phase[order]
            ranks = np.empty(len(phase), dtype=np.intp)
            ranks[order] = np.arange(len(phase))
            for qtran in [.005, .04, .125, .5, .999999999]:
                half = qtran / 2
                for center in [0., half, .125, .5, 1 - half, .999999999, *rng.random(15)]:
                    with self.subTest(size=size, qtran=qtran, center=center):
                        left = np.searchsorted(ordered, center - half, side='right')
                        right = np.searchsorted(ordered, center + half, side='left')
                        values = order[left:right]
                        wrap, wrap_high = None, False
                        if center < half:
                            wrap = np.searchsorted(ordered, center - half + 1., side='left')
                            wrap_high = True
                            values = np.concatenate((values, order[wrap:]))
                        elif center > 1 - half:
                            wrap = np.searchsorted(ordered, center + half - 1., side='right')
                            values = np.concatenate((values, order[:wrap]))
                        np.testing.assert_array_equal(
                            _chronological_indices(order, ranks, left, right, wrap, wrap_high), np.unique(values))

    def test_noise_series_and_thresholds_are_bitwise_identical(self):
        self.assertTrue(UPSTREAM_MATCHES, 'Pinned upstream method changed; audit the optimization before enabling.')
        rng = np.random.default_rng(8831)
        for period, duration in [(.7363, .04), (3.145, .15), (.51, .24), (14., .04)]:
            with self.subTest(period=period):
                t = np.arange(6000) * 2/1440
                t[2000:] += 300; t[4000:] += 650
                t = t[rng.random(len(t)) > .12]
                f = 1 + rng.normal(0, .001, len(t))
                f[abs((t+.1+period/2) % period-period/2) < duration/2] -= .003
                errors = rng.uniform(.0008, .0012, len(t))
                a = TCELightCurve(12345,t,f.copy(),f,errors,period,-.1,duration)
                b = DiscoveryLightCurve(12345,t,f.copy(),f,errors,period,-.1,duration)
                with np.errstate(all='ignore'):
                    a.get_SES_MES(); b.get_SES_MES()
                for attribute in ['SES_series','dep_series','err_series','MES_series','sig_w','sig_r','err']:
                    np.testing.assert_array_equal(getattr(a,attribute),getattr(b,attribute),err_msg=attribute)
                for metric in a.metrics:
                    np.testing.assert_array_equal(a.metrics[metric], b.metrics[metric], err_msg=metric)
                if a.N_transit:
                    self.assertEqual(threshold_audit(a.metrics), threshold_audit(b.metrics))

    def test_exact_noise_series_with_duplicate_times_and_phase_boundary_ties(self):
        rng = np.random.default_rng(71)
        t = np.sort(np.concatenate((np.arange(1200, dtype=np.float64) * .125,
                                    np.arange(0, 1200, 20, dtype=np.float64) * .125)))
        f = 1 + rng.normal(0, .001, len(t))
        errors = rng.uniform(.0008, .0012, len(t))
        for period, epoch, duration in [(1., 0., .25), (2., .125, 1.), (.5, 0., .499999)]:
            with self.subTest(period=period, epoch=epoch, duration=duration):
                a = TCELightCurve(123, t, f.copy(), f, errors, period, epoch, duration)
                b = DiscoveryLightCurve(123, t, f.copy(), f, errors, period, epoch, duration)
                with np.errstate(all='ignore'):
                    a.get_SES_MES(); b.get_SES_MES()
                for attribute in ['SES_series', 'dep_series', 'err_series', 'MES_series', 'sig_w', 'sig_r', 'err']:
                    np.testing.assert_array_equal(getattr(a, attribute), getattr(b, attribute), err_msg=attribute)
                for metric, value in a.metrics.items():
                    np.testing.assert_array_equal(value, b.metrics[metric], err_msg=metric)

    def test_changed_upstream_or_unsupported_inputs_use_original_method(self):
        t=np.arange(500,dtype=float)*.01
        f=np.ones(len(t));e=np.full(len(t),.001)
        b=DiscoveryLightCurve(123,t,f,f,e,1.,0.,.1)
        for active in [True, False]:
            with patch('app.discovery.leo_ses.UPSTREAM_MATCHES', active), patch.object(TCELightCurve,'get_SES_MES') as original:
                if active: b.qtran=1.
                b.get_SES_MES()
                original.assert_called_once_with(replace=False)


if __name__ == '__main__': unittest.main()
