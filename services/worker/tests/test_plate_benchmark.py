"""Check benchmark math/gates, not real plate-solver performance or accuracy."""
import importlib.util
import unittest
from pathlib import Path

import numpy as np
from astropy.wcs import Sip, WCS

PATH = Path(__file__).resolve().parents[3] / "scripts" / "benchmark-plate-solving.py"
SPEC = importlib.util.spec_from_file_location("plate_benchmark", PATH)
benchmark = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(benchmark)


def example_wcs(with_sip=False):
    wcs = WCS(naxis=2)
    wcs.wcs.crpix = [500.5, 400.5]
    wcs.wcs.crval = [31.3, 46.8]
    wcs.wcs.cdelt = [-1 / 3600, 1 / 3600]
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    if with_sip:
        a, b = np.zeros((4, 4)), np.zeros((4, 4))
        a[2, 0], b[0, 2] = 2e-5, -1e-5
        wcs.sip = Sip(a, b, None, None, wcs.wcs.crpix)
        wcs.wcs.ctype = ["RA---TAN-SIP", "DEC--TAN-SIP"]
    return wcs


class BenchmarkTests(unittest.TestCase):
    def test_grid_comparison_uses_sip_at_edges(self):
        reference = example_wcs(True)
        exact = WCS(reference.to_header(relax=True))
        error = benchmark.coordinate_error(exact, reference, 1000, 800)
        self.assertLess(error["pixel_max"], .001)
        error = benchmark.coordinate_error(example_wcs(), reference, 1000, 800)
        self.assertGreater(error["pixel_max"], 4)

    def test_reference_gate_fails_coordinate_regression(self):
        runs = [{"solver": "local", "state": "succeeded"},
                {"solver": "auto", "state": "succeeded", "attempts": [],
                 "local_agreement": {"pixel_max": .1}, "reference_error": {"pixel_max": 3}}]
        result = benchmark.evaluate_gate([{"name": "frame", "has_reference_wcs": True, "runs": runs}], 2)
        self.assertEqual(result["status"], "failed")

    def test_equal_baseline_reference_miss_stays_visible_without_relative_regression(self):
        error = {"pixel_rms": 1.15, "pixel_max": 2.08}
        runs = [{"solver": "local", "state": "succeeded", "reference_error": error},
                {"solver": "auto", "state": "succeeded", "attempts": [],
                 "local_agreement": {"pixel_max": 1e-8}, "reference_error": error}]
        frame = {"name": "frame", "has_reference_wcs": True, "runs": runs}
        gate = benchmark.evaluate_gate([frame], 2)
        self.assertEqual(gate["status"], "failed")
        self.assertEqual(gate["absolute_reference_status"], "failed")
        self.assertEqual(gate["relative_regression_status"], "passed")
        self.assertEqual(benchmark.reference_comparisons([frame])[0]["reference_max_increase_pixels"], 0)

    def test_gate_detects_success_regression(self):
        runs = [{"solver": "local", "state": "succeeded"},
                {"solver": "auto", "state": "timeout", "attempts": []}]
        result = benchmark.evaluate_gate([{"name": "frame", "has_reference_wcs": True, "runs": runs}], 2)
        self.assertEqual(result["status"], "failed")

    def test_unreferenced_agreement_is_incomplete(self):
        runs = [{"solver": "local", "state": "succeeded"},
                {"solver": "auto", "state": "succeeded", "attempts": [],
                 "local_agreement": {"pixel_max": .1}}]
        frame = {"name": "frame", "has_reference_wcs": False, "runs": runs}
        self.assertEqual(benchmark.evaluate_gate([frame], 2)["status"], "incomplete")
        self.assertEqual(benchmark.evaluate_gate([frame], 2, True)["status"], "passed")
        runs[1]["local_agreement"]["pixel_max"] = 4
        self.assertEqual(benchmark.evaluate_gate([frame], 2, True)["status"], "failed")

    def test_failure_classification(self):
        self.assertEqual(benchmark.failure_state(InterruptedError()), "cancelled")
        self.assertEqual(benchmark.failure_state(TimeoutError()), "timeout")
        self.assertEqual(benchmark.failure_state(ValueError("ASTAP did not finish within two minutes.")), "timeout")
        self.assertEqual(benchmark.failure_state(ValueError("ASTAP is unavailable")), "unavailable")
        self.assertEqual(benchmark.failure_state(ValueError("No field matched")), "unsolved")

    def test_speed_gate_reports_slower_or_failed_candidates(self):
        runs = [{"solver": "local", "state": "succeeded", "seconds": 1.},
                {"solver": "auto", "state": "succeeded", "seconds": 2.}]
        frame = {"name": "frame", "runs": runs}
        speed = benchmark.assess_speed([frame])
        self.assertEqual(speed["status"], "failed")
        self.assertEqual(speed["frames"][0]["p95_ratio_auto_over_local"], 2.)
        runs[1]["state"] = "timeout"
        self.assertEqual(benchmark.assess_speed([frame])["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
