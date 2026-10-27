import importlib.util
from pathlib import Path
import unittest
import numpy as np

spec=importlib.util.spec_from_file_location('dip',Path(__file__).with_name('diagnose-discovery-isolated-dip.py'))
dip=importlib.util.module_from_spec(spec)
spec.loader.exec_module(dip)


class BlindIntervalTests(unittest.TestCase):
    def test_deepest_interval_selection_preserves_input(self):
        t=np.arange(0,1,1/1440);y=np.ones(len(t));error=np.full(len(t),.001)
        y[abs(t-.5)<1/48]=.95
        original=y.copy()
        omit,selection=dip.deepest_interval(t,y,error)
        self.assertLess(abs(selection['center_btjd']-.5),2/1440)
        self.assertLessEqual(np.ptp(t[omit]),1/24+1e-12)
        np.testing.assert_array_equal(y,original)
        self.assertGreater(omit.sum(),40)

    def test_sparse_data_not_mistaken_for_complete_event(self):
        with self.assertRaisesRegex(ValueError,'adequately sampled'):
            dip.deepest_interval(np.arange(5.),np.ones(5),np.ones(5))


if __name__=='__main__':unittest.main()
