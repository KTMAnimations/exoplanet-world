import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('check', Path(__file__).with_name('check-discovery-unmatched-native.py'))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class RescueTests(unittest.TestCase):
    def native(self):
        return {'vetting': {'status': 'clear', 'checks': [{'test': t, 'status': 'clear'} for t in check.review.TESTS],
                           'metrics': {'MES': 8, 'new_MES': 8, 'new_N_transit': 3}, 'thresholds': {'MES': 7.1}}}

    def test_requires_clear_complete_strong_native_and_absent_covariance_match(self):
        n = self.native()
        self.assertTrue(check.rescue({'gp_rank': None}, n))
        self.assertFalse(check.rescue({'gp_rank': 1}, n))
        n['vetting']['status'] = 'not_evaluated'
        self.assertFalse(check.rescue({'gp_rank': None}, n))
        n = self.native(); n['vetting']['checks'].pop()
        self.assertFalse(check.rescue({'gp_rank': None}, n))
        n = self.native(); n['vetting']['metrics']['new_MES'] = 6
        self.assertFalse(check.rescue({'gp_rank': None}, n))

    def test_positive_alias_does_not_count_as_recovery(self):
        truth = {'period_days': 2, 'epoch_btjd': 0, 'duration_hours': 2}
        signal = {'period_days': 4, 'epoch_btjd': 0}
        self.assertFalse(check.matches(signal, truth))
        self.assertTrue(check.matches(signal, truth, aliases=True))
        signal['epoch_btjd'] = .5
        self.assertFalse(check.matches(signal, truth, aliases=True))


if __name__ == '__main__':
    unittest.main()
