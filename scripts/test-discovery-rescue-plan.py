import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('plan', Path(__file__).with_name('plan-discovery-rescue-validation.py'))
module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)


def host(tic, label, pipeline='SPOC'):
    return {'tic': str(tic), 'references': [{'tfopwg_disp': label}], 'products': [{'provenance_name': pipeline}]}


class PlanTests(unittest.TestCase):
    def test_exclusions_scope_overlap_and_order_independence(self):
        roster = [host(1, 'CP'), host(2, 'FP'), host(3, 'CP'), host(4, 'CP', 'TESS-SPOC')]
        binaries = [host(1, 'EB'), host(5, 'EB')]
        a, skipped, _ = module.select(roster, binaries, {'3'}, 1)
        b, _, _ = module.select(list(reversed(roster)), list(reversed(binaries)), {'3'}, 1)
        self.assertEqual(a, b)
        self.assertEqual({x['tic'] for x in a}, {'1', '2', '5'})
        self.assertEqual(skipped['eb_host_also_in_TOI_roster'], 1)

    def test_missing_stratum_refuses_smaller_silent_cohort(self):
        with self.assertRaises(ValueError):
            module.select([host(1, 'CP')], [], set(), 1)


if __name__ == '__main__':
    unittest.main()
