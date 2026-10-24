#!/usr/bin/env python3
"""Check published EB units at the boundary to the shared, unchanged scorer."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("eb_benchmark", Path(__file__).with_name("benchmark-discovery-eb.py"))
eb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eb)


class PublishedReference(unittest.TestCase):
    def test_real_catalogue_epoch_and_width_are_converted_in_documented_units(self):
        row = {"signal_id": "1", "bjd0": "1544.1646325467734", "period": "0.3105640362990626", "prim_width_pf": "0.1266051897031619"}
        reference = eb.reference(row, "185259483")
        self.assertAlmostEqual(reference["pl_tranmid"] - 2457000, float(row["bjd0"]), places=8)
        self.assertAlmostEqual(reference["pl_trandurh"], .94365645, places=8)
        self.assertEqual(reference["tfopwg_disp"], "EB")
        self.assertEqual(reference["catalog_row"], row)

    def test_missing_width_is_unscorable_and_unexpected_epoch_units_fail(self):
        row = {"signal_id": "1", "bjd0": "1544", "period": "1", "prim_width_pf": ""}
        self.assertIsNone(eb.reference(row, "1")["pl_trandurh"])
        with self.assertRaisesRegex(ValueError, "BTJD convention"):
            eb.reference({**row, "bjd0": "2458544"}, "1")


if __name__ == "__main__":
    unittest.main()
