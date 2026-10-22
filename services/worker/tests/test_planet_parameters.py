"""Synthetic priors test observer input; these are not real candidate parameters."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.planet_parameters import FIELDS, catalog_mode, require_parameters, validate_parameters

FIXTURE = json.loads((Path(__file__).parent / "fixtures/candidate-parameters.json").read_text())


class CandidateParameterTests(unittest.TestCase):
    def test_catalog_provenance_cannot_describe_an_absent_or_unknown_fit_parameter(self):
        from app.models import ReductionSelection
        selection = {"planet_name": FIXTURE["Planet Name"], "planetary_parameters": FIXTURE,
                     "reference_frame": "science/frame.fits", "target": [10, 10], "comparisons": [[20, 20]],
                     "pixel_binning": "1x1", "filter_name": "V", "latitude": 1, "longitude": 2, "elevation": 10}
        source = {"label": "NASA", "url": "https://exoplanetarchive.ipac.caltech.edu/", "column": "pl_orbper", "retrieved_at": "2026-10-22T00:00:00Z"}
        valid = ReductionSelection(**selection, planetary_parameter_sources={"Orbital Period (days)": source})
        self.assertEqual(valid.planetary_parameters["Orbital Period (days)"], FIXTURE["Orbital Period (days)"])
        for field in ("unknown", "Star Distance (pc)"):
            with self.assertRaisesRegex(ValueError, "Catalog sources"):
                ReductionSelection(**selection, planetary_parameter_sources={field: source})

    def test_exact_designations_and_numeric_or_sexagesimal_coordinates_are_preserved(self):
        for planet in ["TOI-999999.01", "KOI-999999.02", "EPIC 999999999.03"]:
            data = {**FIXTURE, "Planet Name": planet, "Target Star RA": "22:34:24", "Target Star Dec": "+53:36:00"}
            with patch("app.planet_parameters.resolve_planet_coordinates") as lookup:
                result = require_parameters(planet, data)
                lookup.assert_not_called()
            self.assertAlmostEqual(result["Target Star RA"], 338.6)
            self.assertAlmostEqual(result["Target Star Dec"], 53.6)
            self.assertEqual(result["Star Effective Temperature (-) Uncertainty"], 100)
            self.assertEqual(result["Orbital Eccentricity (0 if null)"], 0)
            self.assertIsNone(result["Star Distance (pc)"])
            self.assertEqual(result["Planet Name"], planet)

    def test_every_required_field_is_checked_without_defaults(self):
        for field in FIELDS:
            if field.get("optional"):
                continue
            for value in [None, True, "not a number", float("nan"), float("inf")]:
                with self.subTest(field=field["name"], value=value), self.assertRaisesRegex(ValueError, "Missing or invalid"):
                    validate_parameters({**FIXTURE, field["name"]: value}, FIXTURE["Planet Name"])
        for field, value in [("Orbital Eccentricity (0 if null)", 1), ("Orbital Period (days)", 0),
                             ("Orbital Period Uncertainty", 0), ("Target Star RA", "24:00:00"),
                             ("Target Star Dec", "90:00:01"), ("Target Star RA", "22:60:00")]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_parameters({**FIXTURE, field: value}, FIXTURE["Planet Name"])

    def test_different_planet_and_suffix_are_rejected_and_extra_fields_are_not_copied(self):
        for planet in ["TOI-999999.02", "TOI-999998.01", "WASP-12 b"]:
            with self.assertRaisesRegex(ValueError, "selected candidate"):
                validate_parameters(FIXTURE, planet)
        result = validate_parameters({**FIXTURE, "Directory with FITS files": "/untrusted", "unknown": {"x": 42}}, FIXTURE["Planet Name"])
        self.assertNotIn("Directory with FITS files", result)
        self.assertNotIn("unknown", result)

    def test_missing_candidate_priors_fail_before_reduction_but_confirmed_aliases_keep_nasa(self):
        with patch("app.planet_parameters.resolve_planet_coordinates", return_value={"planet_name": FIXTURE["Planet Name"]}):
            with self.assertRaisesRegex(ValueError, "Insufficient candidate information"):
                require_parameters(FIXTURE["Planet Name"])
        with patch("app.planet_parameters.resolve_planet_coordinates", return_value={"planet_name": "K2-156 b"}):
            self.assertIsNone(require_parameters("EPIC 201110617.01"))
        with patch("app.planet_parameters.resolve_planet_coordinates") as lookup:
            self.assertIsNone(require_parameters("WASP-12 b"))
            lookup.assert_not_called()

    def test_only_validated_explicit_observer_priors_choose_override(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inits.json"
            path.write_text(json.dumps({"planetary_parameters": FIXTURE}))
            self.assertEqual(catalog_mode(path), "-nea")
            path.write_text(json.dumps({"planetary_parameters": FIXTURE, "exoplanet_world_parameter_source": "observer"}))
            self.assertEqual(catalog_mode(path), "-ov")
            path.write_text(json.dumps({"planetary_parameters": {"Planet Name": FIXTURE["Planet Name"]}, "exoplanet_world_parameter_source": "observer"}))
            with self.assertRaises(ValueError):
                catalog_mode(path)
            self.assertEqual(catalog_mode(path, refit=True), "-ov")
