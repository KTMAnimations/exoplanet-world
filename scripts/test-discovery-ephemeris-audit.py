import copy
import importlib.util
from pathlib import Path
import unittest


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


audit = module('ephemeris_audit', 'audit-discovery-ephemerides.py')
fixture = module('stage_fixture', 'test-discovery-development-audit.py').fixture


class EphemerisTests(unittest.TestCase):
    def source(self):
        return {'pl_name': 'fixture b', 'tic_id': 'TIC 123', 'pl_orbper': 2,
                'pl_tranmid': 2457010.5, 'default_flag': 1}

    def test_timing_change_does_not_mutate_inputs(self):
        rows, predictions = fixture()
        original = copy.deepcopy(rows)
        result = audit.compare(rows, predictions, [self.source()])
        self.assertEqual(result['original_groups']['positive']['retained'], 1)
        self.assertEqual(result['published_timing_groups']['positive']['retained'], 0)
        self.assertEqual(rows, original)

    def test_unresolved_preserves_original_and_reports_reason(self):
        rows, predictions = fixture()
        for sources, state in [([], 'no_published_identity'),
                               ([{**self.source(), 'pl_tranmid': None}], 'missing_published_epoch'),
                               ([self.source(), {**self.source(), 'pl_name': 'fixture c'}], 'ambiguous')]:
            result = audit.compare(rows, predictions, sources)
            self.assertEqual(result['references'][0]['state'], state)
            self.assertEqual(result['original_groups'], result['published_timing_groups'])

    def test_rejects_nondefault_duplicate_and_holdout(self):
        rows, predictions = fixture()
        for sources in [[{**self.source(), 'default_flag': 0}], [self.source(), self.source()]]:
            with self.assertRaises(ValueError):
                audit.compare(rows, predictions, sources)
        rows[0]['partition'] = 'sealed-test'
        with self.assertRaises(ValueError):
            audit.compare(rows, predictions, [self.source()])


if __name__ == '__main__':
    unittest.main()
