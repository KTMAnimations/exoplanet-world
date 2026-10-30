import copy
import json
from pathlib import Path
import tempfile
import unittest

from app.liverpool_setup import _profiles, setup_from_metadata, validate_report
from app.automation import SubmissionError


class LiverpoolSubmissionTests(unittest.TestCase):
    def setUp(self):
        # The original sample header is shared with worker tests without importing
        # the worker's app package or starting any services.
        import ast
        source = Path(__file__).resolve().parents[2] / "worker/tests/test_liverpool.py"
        node = next(node for node in ast.parse(source.read_text()).body if isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "HEADER" for t in node.targets))
        self.header = ast.literal_eval(node.value)
        self.metadata = {**_profiles.metadata(self.header), "latitude": 28.7624, "longitude": -17.8792, "elevation": 2363}

    def test_equipment_comes_from_original_detector_site_filter_and_binning(self):
        setup = setup_from_metadata(self.metadata)
        self.assertEqual(setup["equipment_name"], "Liverpool IO:O SDSS-I 2x2")
        self.assertEqual(setup["aperture"], "2000")
        self.assertEqual(setup["camera"], "IO:O e2v CCD 231-84")
        self.assertEqual(setup["filters"], "SDSS-I")
        changed = copy.deepcopy(self.metadata)
        changed["liverpool"]["FILTER2"] = "ND1.5"
        with self.assertRaises(SubmissionError):
            setup_from_metadata(changed)

    def test_rise_equipment_and_report_use_the_original_kg5_custom_band(self):
        fixture = Path(__file__).resolve().parents[2] / "worker/tests/fixtures/rise-2013-header.json"
        header = json.loads(fixture.read_text())["header"]
        setup = {**_profiles.metadata(header), "latitude": 28.7624, "longitude": -17.8792, "elevation": 2363}
        equipment = setup_from_metadata(setup)
        self.assertEqual(equipment["equipment_name"], "Liverpool RISE og515+kg5 2x2")
        self.assertEqual(equipment["pixel_width"], "13")
        with tempfile.TemporaryDirectory() as temporary:
            report = Path(temporary) / "AAVSO.txt"
            for bounds, accepted in [([514.979, 691.048], True), ([515.158, 700.690], False)]:
                report.write_text("#FILTER-XC=" + json.dumps({"name": "N/A", "desc": "Custom",
                    "fwhm": [{"value": value, "units": "nm"} for value in bounds]}))
                if accepted:
                    validate_report(setup, report)
                else:
                    with self.assertRaises(SubmissionError):
                        validate_report(setup, report)

    def test_report_requires_exact_custom_passband_and_rejects_generic_alias(self):
        with tempfile.TemporaryDirectory() as temporary:
            report = Path(temporary) / "AAVSO.txt"
            for code, desc, bounds, accepted in [
                ("N/A", "Custom", [695.694, 834.847], True),
                ("SI", "Sloan i", [695.694, 834.847], False),
                ("N/A", "Custom", [690., 850.], False),
                ("N/A", "Custom", [float("nan"), 834.847], False),
            ]:
                report.write_text("#FILTER-XC=" + json.dumps({"name": code, "desc": desc,
                    "fwhm": [{"value": value, "units": "nm"} for value in bounds]}))
                if accepted:
                    validate_report(self.metadata, report)
                else:
                    with self.assertRaises(SubmissionError):
                        validate_report(self.metadata, report)

    def test_current_rise_keeps_its_exact_custom_response_through_submission(self):
        fixtures = Path(__file__).resolve().parents[2] / "worker/tests/fixtures"
        header = json.loads((fixtures / "rise-2025-header.json").read_text())["header"]
        setup = {**_profiles.metadata(header), "latitude": 28.7624, "longitude": -17.8792, "elevation": 2363}
        self.assertEqual(setup_from_metadata(setup)["filters"], "V+R")
        self.assertEqual(setup["liverpool"]["FILTER1"], "og515+kg5")
        with tempfile.TemporaryDirectory() as temporary:
            report = Path(temporary) / "AAVSO.txt"
            for code, bounds, accepted in [("N/A", [515.158, 700.690], True),
                                           ("N/A", [514.979, 691.048], False), ("V", [515.158, 700.690], False)]:
                report.write_text("#FILTER-XC=" + json.dumps({"name": code, "desc": "Custom",
                    "fwhm": [{"value": value, "units": "nm"} for value in bounds]}))
                if accepted:
                    validate_report(setup, report)
                else:
                    with self.assertRaises(SubmissionError):
                        validate_report(setup, report)

    def test_sdss_z_report_and_equipment_use_the_verified_instrument_response(self):
        setup = copy.deepcopy(self.metadata)
        setup["liverpool"]["FILTER1"] = "SDSS-Z"
        self.assertEqual(setup_from_metadata(setup)["filters"], "SDSS-Z")
        with tempfile.TemporaryDirectory() as temporary:
            report = Path(temporary) / "AAVSO.txt"
            for code, bounds, accepted in [("N/A", [834.707, 938.448], True),
                                           ("SZ", [834.707, 938.448], False), ("N/A", [820., 1000.], False)]:
                report.write_text("#FILTER-XC=" + json.dumps({"name": code, "desc": "Custom",
                    "fwhm": [{"value": value, "units": "nm"} for value in bounds]}))
                if accepted:
                    validate_report(setup, report)
                else:
                    with self.assertRaises(SubmissionError):
                        validate_report(setup, report)


if __name__ == "__main__":
    unittest.main()
