import importlib.util
from pathlib import Path
import unittest
import numpy as np

spec=importlib.util.spec_from_file_location('depths',Path(__file__).with_name('diagnose-discovery-known-timing.py'))
depths=importlib.util.module_from_spec(spec)
spec.loader.exec_module(depths)


class EventSensitivityTests(unittest.TestCase):
    def measure(self, repeated):
        t=np.arange(0,5,.005);reference={'period_days':1.,'epoch_btjd':.5,'duration_hours':2.4}
        inside=abs(depths.phase(t,1.,.5))<.04
        y=np.ones(len(t));y[inside if repeated else inside&(t<1)]-=.01
        return depths.depths(t,y,np.full(len(t),.001),reference,np.zeros(len(t),bool))

    def test_single_dip_is_exposed_without_removing_it(self):
        result=self.measure(False)
        self.assertGreater(result['diagonal_snr'],10)
        self.assertAlmostEqual(result['leave_one_event_out_diagonal_snr_min'],0.,places=8)
        self.assertEqual(result['event_count'],5)
        self.assertEqual(len(result['events']),5)

    def test_repeated_dips_survive_each_single_event_removal(self):
        result=self.measure(True)
        self.assertGreater(result['leave_one_event_out_diagonal_snr_min'],10)
        self.assertAlmostEqual(result['weighted_depth_ppm'],10000.,places=6)


if __name__=='__main__':unittest.main()
