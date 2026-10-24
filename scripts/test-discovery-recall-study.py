#!/usr/bin/env python3
"""Protect scientific endpoints and keep held-out outcomes out of diagnosis."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('recall_study', Path(__file__).with_name('study-discovery-recall.py'))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


class RecallStudy(unittest.TestCase):
    def test_other_partition_scientific_payloads_are_not_deserialized(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'results.jsonl'
            row = {'tic': '1', 'partition': 'development', 'candidates': []}
            path.write_bytes(json.dumps(row).encode() + b'\n{"partition": "sealed-test", "outcomes": INVALID_JSON}\n')
            self.assertEqual(list(study.read_rows(path, 'development')), [row])
            with self.assertRaises(json.JSONDecodeError):
                list(study.read_rows(path, 'sealed-test'))

    def test_original_strict_endpoint_does_not_turn_aliases_into_exact_recovery(self):
        truth = {'pl_orbper': 4., 'pl_tranmid': 2458001., 'pl_trandurh': 2.}
        self.assertTrue(study.strict_match({'period_days': 4., 'epoch_btjd': 1009.}, truth))
        self.assertFalse(study.strict_match({'period_days': 8., 'epoch_btjd': 1001.}, truth))
        self.assertFalse(study.strict_match({'period_days': 4.008, 'epoch_btjd': 1001.}, truth))
        self.assertFalse(study.strict_match({'period_days': 4., 'epoch_btjd': 1001.2}, truth))

    def test_missing_published_ephemeris_is_not_guessed(self):
        candidate = {'period_days': 4., 'epoch_btjd': 1001.}
        for missing in ('pl_orbper', 'pl_tranmid', 'pl_trandurh'):
            truth = {'pl_orbper': 4., 'pl_tranmid': 2458001., 'pl_trandurh': 2.}
            truth[missing] = None
            self.assertFalse(study.strict_match(candidate, truth))


if __name__ == '__main__':
    unittest.main()
