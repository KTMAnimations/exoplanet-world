import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('secondary', Path(__file__).with_name('check-discovery-secondary-rescue.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class PeriodRelationshipTests(unittest.TestCase):
    def test_related_periods_stay_visible_in_either_order(self):
        for a, b in [(8.874154, 8.876024), (3.738228, 3.739831), (2, 4), (2, 6), (1.011536, 7.1335)]:
            self.assertTrue(module.related(a, b))
            self.assertTrue(module.related(b, a))

    def test_unrelated_companion_can_still_be_masked(self):
        self.assertFalse(module.related(1, 7.2))
        self.assertFalse(module.related(2, 3))


if __name__ == '__main__':
    unittest.main()
