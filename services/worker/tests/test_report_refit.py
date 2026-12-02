import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.models import RefitSettings
from app.report_refit import STELLAR_KEYS, inspect_report, parse_report, prepare_refit


def report_text(**changes):
    priors = {key: {"value": str(value), "uncertainty": "0.01"} for key, value in (("Period", 2), ("Rp/R*", .1), ("a/R*", 8), ("inc", 89), ("ecc", 0))}
    headers = {"TYPE": "EXOPLANET", "OBSCODE": "TEST", "SECONDARY_OBSCODES": "1,OTHER", "DELIM": ",", "DATE_TYPE": "BJD_TDB", "MEASUREMENT_TYPE": "Rnflux",
               "EXOPLANET_NAME": "WASP-12 b", "BINNING": "2x2", "OBSTYPE": "CCD", "FILTER": "V", "EXPOSURE_TIME": "60",
               "PRIORS-XC": json.dumps(priors), "RESULTS-XC": json.dumps({"Tc": {"value": "2459000.1", "uncertainty": "0.001"}}),
               "FILTER-XC": json.dumps({"fwhm": [{"value": "500"}, {"value": "600"}]}), "COMP_STAR-XC": "null"}
    headers.update(changes)
    return "\n".join(f"#{key}={value}" for key,value in headers.items())+"\n"+"\n".join(f"{2459000+i*.005:.8f},1.0001,0.001,1.2,1" for i in range(30))+"\n"


class ReportRefitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.file = self.root / "input.txt"
        self.file.write_text(report_text())

    def tearDown(self):
        self.temp.cleanup()

    def settings(self):
        stellar = {key: .1 for key in STELLAR_KEYS}
        stellar.update(ra=95, dec=30, st_teff=6000, st_tefferr1=100, st_tefferr2=100, st_met=0, st_logg=4.3)
        return RefitSettings(revision=parse_report(self.file)["revision"], latitude=31.68, longitude=-110.88, elevation=1268, telescope="Cecilia", width=650, height=500, exposure=60, omega=0, stellar=stellar)

    def test_import_and_refit_preserve_measurements_observer_codes_and_original(self):
        before = self.file.read_bytes()
        parsed = parse_report(self.file)
        metadata = prepare_refit(self.file, self.root, "TEST", self.settings())
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(metadata.frame_count, 30)
        inits = json.loads(Path(metadata.initialization_path).read_text())
        np.testing.assert_array_equal(np.loadtxt(self.root / "refit-input.txt", delimiter=","), parsed["rows"])
        self.assertEqual(inits["optional_info"]["Pre-reduced File Time Format (BJD_TDB, JD_UTC, MJD_UTC)"], "BJD_TDB")
        self.assertEqual(inits["planetary_parameters"]["Orbital Period (days)"], 2)
        self.assertEqual(inits["planetary_parameters"]["Published Mid-Transit Time (BJD-UTC)"], 2459000.1)
        self.assertEqual(inits["planetary_parameters"]["Star Effective Temperature (-) Uncertainty"], 100)
        self.assertEqual(inits["user_info"]["Secondary Observer Codes (blank if none)"], "OTHER")
        self.assertEqual(inits["optional_info"]["Comparison Star used in Photometry (leave blank if none)"], {})
        self.assertEqual(json.loads((self.root / "observing-setup.json").read_text())["instrument"], "micro")

    def test_an_observer_mid_transit_inside_the_light_curve_replaces_only_that_prior_and_is_recorded(self):
        chosen = self.settings().model_copy(update={"mid_transit": 2459000.06, "mid_transit_uncertainty": 0.0004, "mid_transit_source": "Published forecast (doi:10.1/example)"})
        inits = json.loads(Path(prepare_refit(self.file, self.root, "TEST", chosen).initialization_path).read_text())
        parameters = inits["planetary_parameters"]
        self.assertEqual((parameters["Published Mid-Transit Time (BJD-UTC)"], parameters["Mid-Transit Time Uncertainty"]), (2459000.06, 0.0004))
        self.assertEqual((parameters["Orbital Period (days)"], parameters["Orbital Inclination (deg)"]), (2, 89))
        self.assertIn("Mid-transit prior set by the observer to 2459000.060000 +/- 0.000400 BJD_TDB (Published forecast (doi:10.1/example))", inits["user_info"]["Observing Notes"])
        self.assertIn("observer-supplied mid-transit prior", (self.root / "refit-manifest.json").read_text())
        # A time outside the measurements cannot be the transit they contain.
        outside = chosen.model_copy(update={"mid_transit": 2459001.0})
        with self.assertRaisesRegex(ValueError, "within this light curve"):
            prepare_refit(self.file, self.root, "TEST", outside)
        # The time, its uncertainty and its source travel together.
        base = self.settings().model_dump()
        with self.assertRaises(ValueError):
            RefitSettings(**{**base, "mid_transit": 2459000.06})
        # Without a chosen time the report's fitted value starts the fit, as before.
        unchanged = json.loads(Path(prepare_refit(self.file, self.root, "TEST", self.settings()).initialization_path).read_text())
        self.assertEqual(unchanged["planetary_parameters"]["Published Mid-Transit Time (BJD-UTC)"], 2459000.1)
        self.assertNotIn("Mid-transit prior", unchanged["user_info"]["Observing Notes"])

    def test_foreign_observer_or_stale_report_never_creates_new_fit(self):
        for observer, settings in (("OTHER", self.settings()), ("TEST", self.settings().model_copy(update={"revision": "a"*64}))):
            with self.assertRaises(ValueError):
                prepare_refit(self.file, self.root, observer, settings)
            self.assertFalse((self.root / "inits.json").exists())

    def test_public_report_copy_explains_missing_refit_metadata_without_guessing_measurement_units(self):
        public_keys = {"TYPE", "OBSCODE", "SECONDARY_OBSCODES", "EXOPLANET_NAME", "DELIM", "DATE_TYPE", "OBSTYPE", "FILTER", "PRIORS", "RESULTS"}
        public = [line for line in report_text().splitlines() if not line.startswith("#") or line[1:].split("=", 1)[0] in public_keys]
        self.file.write_text("\n".join(public) + "\n")
        before = self.file.read_bytes()
        with self.assertRaisesRegex(ValueError, "Report lacks refit metadata. Use the original EXOTIC report."):
            parse_report(self.file)
        self.assertEqual(self.file.read_bytes(), before)
        self.assertFalse((self.root / "inits.json").exists())

    def test_non_exoplanet_wrong_time_scale_nonfinite_or_duplicate_times_are_rejected(self):
        texts = [report_text(TYPE="STANDARD"), report_text(DATE_TYPE="JD_UTC"), report_text(PRIORS_XC="{}"), report_text().replace("1.0001", "nan"), report_text().replace("2459000.00500000", "2459000.00000000")]
        # A bad header name cannot substitute for the actual required metadata.
        texts[2] = report_text(**{"PRIORS-XC": "{}"})
        for text in texts:
            self.file.write_text(text)
            with self.assertRaises(ValueError):
                parse_report(self.file)

    def test_lookup_failure_leaves_explicit_missing_fields_and_caches_review(self):
        with patch("app.report_refit.query_stellar", side_effect=ValueError("unavailable")):
            review = inspect_report(self.file, self.root)
        self.assertTrue(all(value is None for value in review["stellar"].values()))
        self.assertIn("unavailable", review["stellar_source"])
        with patch("app.report_refit.query_stellar", side_effect=AssertionError("Should use cache")):
            self.assertEqual(inspect_report(self.file, self.root), review)

    def test_native_limb_darkening_honors_report_bounds_without_alias_override(self):
        try:
            import ast
            import importlib.util
            import re
            from exotic.api.ld import LimbDarkening, ld_re_punct_p
        except ImportError:
            self.skipTest("EXOTIC is installed in CI")
        # Importing the EXOTIC CLI updates remote astronomy databases. Execute
        # its actual filter helpers without unrelated module startup/network IO.
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        tree = ast.parse(source.read_text())
        names = {"nonlinear_ld", "check_all_standard_filters", "custom_range"}
        helpers = ast.Module(body=[node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names], type_ignores=[])
        namespace = {"LimbDarkening": LimbDarkening, "re": re, "ld_re_punct_p": ld_re_punct_p,
                     "user_input": lambda *args, **kwargs: self.fail("Unexpected native filter prompt")}
        exec(compile(helpers, str(source), "exec"), namespace)
        metadata = prepare_refit(self.file, self.root, "TEST", self.settings())
        inits = json.loads(Path(metadata.initialization_path).read_text())
        info = {"filter": inits["user_info"]["Filter Name (aavso.org/filters)"], "wl_min": inits["optional_info"]["Filter Minimum Wavelength (nm)"], "wl_max": inits["optional_info"]["Filter Maximum Wavelength (nm)"]}
        ld = LimbDarkening({})
        with patch.object(ld, "calculate_ld"), patch("builtins.input", side_effect=AssertionError("Unexpected filter prompt")):
            namespace["nonlinear_ld"](ld, info)
        self.assertEqual((ld.wl_min, ld.wl_max), (500,600))

    def test_exotic_prereduced_inputs_need_no_interactive_prompts(self):
        try:
            from exotic.inputs import Inputs
        except ImportError:
            self.skipTest("EXOTIC is installed in CI")
        metadata = prepare_refit(self.file, self.root, "TEST", self.settings())
        parameters = {key: None for key in ("ra", "dec", "pName", "sName", "pPer", "pPerUnc", "midT", "midTUnc", "rprs", "rprsUnc", "aRs", "aRsUnc", "inc", "incUnc", "omega", "ecc", "teff", "teffUncPos", "teffUncNeg", "met", "metUncPos", "metUncNeg", "logg", "loggUncPos", "loggUncNeg", "dist", "pm_ra", "pm_dec")}
        with patch("builtins.input", side_effect=AssertionError("Unexpected EXOTIC prompt")):
            inputs = Inputs(init_opt="y")
            _, parameters = inputs.search_init(metadata.initialization_path, parameters)
            info, _ = inputs.prereduced(parameters["pName"])
        self.assertEqual(info["file_time"], "BJD_TDB")
        self.assertEqual(parameters["pPer"], 2)
