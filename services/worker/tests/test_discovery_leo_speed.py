import unittest
from unittest.mock import patch
import numpy as np
from leo_vetter.main import TCELightCurve
from app.discovery.leo_ses import DiscoveryLightCurve, UPSTREAM_MATCHES
from app.discovery.reports import threshold_audit


class IdenticalVetting(unittest.TestCase):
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
