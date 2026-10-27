import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('guard', Path(__file__).with_name('check-discovery-sameperiod-guard.py'))
guard = importlib.util.module_from_spec(spec); spec.loader.exec_module(guard)


class GuardTests(unittest.TestCase):
    def test_same_period_is_symmetric_but_integer_ratios_are_not(self):
        self.assertTrue(guard.same_period(3.738228, 3.739831))
        self.assertTrue(guard.same_period(3.739831, 3.738228))
        for a, b in [(1.011536, 7.1335), (2, 4), (2, 6)]:
            self.assertFalse(guard.same_period(a, b))

    def test_measurements_reused_only_for_exact_mask_identity(self):
        arms = {'masked': {'masked_ranks': [1]}, 'visible': {'masked_ranks': []}}
        self.assertEqual(guard.select_arm(1, [(1, 7)], arms), 'masked')
        self.assertEqual(guard.select_arm(1, [(1, 1.005)], arms), 'visible')
        with self.assertRaises(ValueError):
            guard.select_arm(1, [(1, 7), (2, 3)], arms)


if __name__ == '__main__':
    unittest.main()
