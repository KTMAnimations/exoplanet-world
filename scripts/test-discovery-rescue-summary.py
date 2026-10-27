import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('summary', Path(__file__).with_name('summarize-discovery-rescue-validation.py'))
module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)


class SummaryTests(unittest.TestCase):
    def fixture(self, label):
        return {'review_alert_ranks': [1], 'experimental_rescue': {'alternative_alert_ranks': [1, 2], 'checks': [{'state': 'unavailable'}]},
                'scores': [{'toi': 'fixture', 'disposition': label, 'matched_ranks': [], 'aliases': [2],
                            'scorable': True, 'observable_periodic': True, 'within_declared_search': True}]}

    def test_alias_is_not_positive_recovery_but_is_negative_alert(self):
        self.assertFalse(module.grade(self.fixture('CP'))['references'][0]['alternative'])
        self.assertTrue(module.grade(self.fixture('EB'))['references'][0]['alternative'])

    def test_unknown_reference_and_unavailable_guard_never_become_success(self):
        row = module.grade(self.fixture('PC'))
        self.assertEqual(row['references'], [])
        self.assertEqual(row['passed_rescues'], 0)
        self.assertEqual(row['guard_failures'], 1)


if __name__ == '__main__':
    unittest.main()
