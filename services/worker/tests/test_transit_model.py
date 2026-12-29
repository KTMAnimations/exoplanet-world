import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from app.transit_model import FIELDS, EXTRA_COLUMNS, archive_parameters, download_planet, nasa_parameters, saved_result, report_result, curve_from_text


def row(**changes):
    result = {"pl_name": "TrES-3 b"}
    for field, value in zip(FIELDS.values(), [.1655, 5.926, 81.85, 1.30618581, 1.4177746]):
        result.update({field: value, field + "err1": .002, field + "err2": -.003, field + "lim": 0})
    result.update({field: None for field in EXTRA_COLUMNS})
    return {**result, **changes}


def response(body, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = (body if isinstance(body, str) else json.dumps(body)).encode()
    result._content_consumed = True
    return result


class TransitCatalogTests(unittest.TestCase):
    def setUp(self):
        identity = patch("app.transit_model.resolve_planet_coordinates", return_value=None)
        self.identity = identity.start(); self.addCleanup(identity.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        environment = patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": self.directory.name})
        environment.start(); self.addCleanup(environment.stop)
        get = patch("app.transit_model.requests.get")
        self.get = get.start(); self.addCleanup(get.stop)
        self.get.return_value = response([row()])

    def test_uppercase_fits_planet_matches_the_canonical_name_and_preserves_errors(self):
        value, error = nasa_parameters("TRES-3 b")
        self.assertIsNone(error)
        self.assertEqual(value["planetName"], "TrES-3 b")
        self.assertIn("lower(replace(replace(replace(pl_name,'-',''),' ',''),'_',''))='tres3b'", self.get.call_args.kwargs["params"]["query"])
        self.assertEqual(value["parameters"]["radiusRatio"], {"value": .1655, "plus": .002, "minus": .003, "kind": "published"})
        self.assertIn("TrES-3%20b", value["sourceUrl"])
        self.assertFalse(value["stale"])

    def test_successful_values_survive_subsequent_requests_without_network(self):
        first, _ = nasa_parameters("TRES-3 b")
        self.get.side_effect = AssertionError("A warm lookup must use its persistent cache")
        second, _ = nasa_parameters("TrES-3 b")
        self.assertEqual(first, second)
        self.assertEqual(self.get.call_count, 1)

    def test_host_formatting_variants_share_a_verified_catalog_entry(self):
        self.get.return_value = response([row(pl_name="HAT-P-32 b")])
        first, error = nasa_parameters("HATP-32 b")
        self.assertIsNone(error)
        self.assertEqual(first["planetName"], "HAT-P-32 b")
        second, _ = nasa_parameters("hat_p_32 b")
        self.assertEqual(second, first)
        self.assertEqual(self.get.call_count, 1)
        self.get.return_value = response([row(pl_name="HAT-P-32 c")])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            download_planet("HATP-32 b")

    def test_verified_alias_fetches_canonical_values_and_keeps_a_warm_cache(self):
        self.identity.return_value = {"planet_name": "WASP-11 b", "ra": 47., "dec": 30.}
        self.get.side_effect = [response([]), response([row(pl_name="WASP-11 b")])]
        first, error = nasa_parameters("HATP-10 b")
        self.assertIsNone(error)
        self.assertEqual(first["planetName"], "WASP-11 b")
        self.get.side_effect = AssertionError("Use the saved verified identity")
        second, error = nasa_parameters("HATP-10 b")
        self.assertEqual(first, second)
        self.assertIsNone(error)

    def test_normalized_catalog_collisions_and_different_stellar_components_are_rejected(self):
        for requested, rows in [
            ("WASP77 A b", [row(pl_name="WASP-77 B b")]),
            ("HATP32 b", [row(pl_name="HAT-P-32 b"), row(pl_name="HATP-32 b")]),
            ("2MASS J123456123456 b", [row(pl_name="2MASS J123456-123456 b")]),
        ]:
            with self.subTest(requested=requested):
                self.get.return_value = response(rows)
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    download_planet(requested)

    def test_transient_http_and_malformed_response_retry_before_recovering(self):
        for failure in [response("upstream error", 503), response("<html>outage</html>"), response({"error": "offline"})]:
            self.get.side_effect = [failure, response([row()])]
            self.assertEqual(download_planet("TRES-3 b")["pl_name"], "TrES-3 b")
        self.get.side_effect = [response([row(pl_name="Different b")])] * 2
        with self.assertRaisesRegex(ValueError, "temporarily unavailable"):
            download_planet("TRES-3 b")

    def test_saved_values_remain_visible_during_a_catalog_outage(self):
        first, _ = nasa_parameters("TRES-3 b")
        path = next(Path(self.directory.name).rglob("*.json"))
        saved = json.loads(path.read_text()); saved["fetched"] -= 90000
        path.write_text(json.dumps(saved))
        self.get.side_effect = requests.Timeout()
        stale, error = nasa_parameters("TRES-3 b")
        self.assertEqual(stale["parameters"], first["parameters"])
        self.assertTrue(stale["stale"])
        self.assertIn("saved published values", error)
        self.assertNotEqual(stale["fetchedAt"], first["fetchedAt"])

    def test_expired_cache_and_missing_names_never_invent_parameters(self):
        nasa_parameters("TRES-3 b")
        path = next(Path(self.directory.name).rglob("*.json"))
        saved = json.loads(path.read_text()); saved["fetched"] -= 31 * 86400
        path.write_text(json.dumps(saved)); self.get.side_effect = requests.Timeout()
        value, error = nasa_parameters("TRES-3 b")
        self.assertIsNone(value); self.assertIn("unavailable", error)
        self.get.side_effect = None; self.get.return_value = response([])
        value, error = nasa_parameters("Unknown b")
        self.assertIsNone(value); self.assertIn("no published entry", error)

    def test_partial_geometry_and_upper_limits_do_not_discard_other_values(self):
        self.get.return_value = response([row(pl_ratror=None, pl_orbincllim=1)])
        value, error = nasa_parameters("TRES-3 b")
        self.assertIsNone(error)
        self.assertIsNone(value["parameters"]["radiusRatio"])
        self.assertIsNone(value["parameters"]["depthPercent"])
        self.assertIsNone(value["parameters"]["inclination"])
        self.assertEqual(value["parameters"]["scaledAxis"]["value"], 5.926)

    def test_toi2096_axis_uses_only_measurements_from_the_same_publication(self):
        source = '<a href=https://ui.adsabs.harvard.edu/abs/2023A&A...672A..70P/abstract>Pozuelos et al. 2023</a>'
        published = row(pl_name='TOI-2096 b', pl_ratdor=None, pl_orbsmax=.025, st_rad=.235)
        for field in ('pl_orbsmax', 'st_rad', 'pl_ratror', 'pl_orbincl'):
            published[field + '_reflink'] = source
        derived = archive_parameters(published)['scaledAxis']
        self.assertAlmostEqual(derived['value'], 22.8757612415, places=6)
        self.assertEqual(derived['kind'], 'derived')
        self.assertIsNone(derived['plus']); self.assertIsNone(derived['minus'])
        self.assertEqual(derived['derivedFrom'], ['pl_orbsmax', 'st_rad'])
        for changes in [
            {'st_rad_reflink': 'another publication'}, {'pl_orbincl_reflink': None},
            {'pl_ratror_reflink': 'another publication'}, {'pl_orbsmax': 0}, {'st_rad': -1},
            {'st_rad': None}, {'pl_orbsmaxlim': 1}, {'st_radlim': -1}, {'pl_ratdorlim': 1},
        ]:
            with self.subTest(changes=changes):
                self.assertIsNone(archive_parameters({**published, **changes})['scaledAxis'])
        direct = archive_parameters({**published, 'pl_ratdor': 23.1})['scaledAxis']
        self.assertEqual(direct['kind'], 'published'); self.assertEqual(direct['value'], 23.1)

    def test_old_fresh_cache_fetches_new_derivation_fields_and_survives_outages(self):
        nasa_parameters('TRES-3 b')
        path = next(Path(self.directory.name).rglob('*.json'))
        saved = json.loads(path.read_text()); saved['version'] = 2
        path.write_text(json.dumps(saved))
        nasa_parameters('TRES-3 b')
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(json.loads(path.read_text())['version'], 3)
        path.write_text(json.dumps(saved)); self.get.side_effect = requests.Timeout()
        value, error = nasa_parameters('TRES-3 b')
        self.assertIsNotNone(value['parameters']['radiusRatio'])
        self.assertTrue(value['stale']); self.assertIn('saved', error)

    def test_refresh_bypasses_an_older_fresh_cache_and_failed_refresh_keeps_it(self):
        nasa_parameters("TRES-3 b")
        path = next(Path(self.directory.name).rglob("*.json"))
        saved = json.loads(path.read_text()); saved["fetched"] -= 60
        path.write_text(json.dumps(saved))
        self.get.return_value = response([row(pl_ratror=.17)])
        current, _ = nasa_parameters("TRES-3 b", refresh=True)
        self.assertEqual(current["parameters"]["radiusRatio"]["value"], .17)
        self.assertEqual(self.get.call_count, 2)

    def test_oversized_or_wrong_schema_response_is_not_cached(self):
        for body in [" " * (129 * 1024), [{"pl_name": "TrES-3 b"}]]:
            self.get.side_effect = None; self.get.return_value = response(body)
            value, error = nasa_parameters("TRES-3 b")
            self.assertIsNone(value); self.assertIn("unavailable", error)
            self.assertEqual(list(Path(self.directory.name).rglob("*.json")), [])


class SavedTransitResultTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(); self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name); self.output = self.root / "output"; self.output.mkdir()
        self.priors = {key: {"value": value, "uncertainty": .01} for key, value in (("Rp/R*", .1), ("a/R*", 8), ("Period", 2))}
        self.results = {key: {"value": value, "uncertainty": uncertainty} for key, value, uncertainty in (("Rp/R*", .15, .02), ("inc", 88, .3), ("Duration", .05, .005))}
        self.write()

    def write(self):
        (self.output / "AAVSO_TrES-3_b.txt").write_text("#EXOPLANET_NAME=TrES-3 b\n#PRIORS-XC=" + json.dumps(self.priors) + "\n#RESULTS-XC=" + json.dumps(self.results) + "\n")

    def test_reads_the_measured_fit_and_labels_held_parameters(self):
        original = (self.output / "AAVSO_TrES-3_b.txt").read_bytes()
        params = saved_result(self.root, "TRES-3 b")["parameters"]
        self.assertEqual(params["radiusRatio"]["value"], .15)
        self.assertEqual(params["inclination"]["kind"], "fitted")
        self.assertEqual(params["period"]["kind"], "fixed")
        self.assertEqual(params["scaledAxis"]["kind"], "fixed")
        self.assertAlmostEqual(params["durationHours"]["value"], 1.2)
        self.assertAlmostEqual(params["durationHours"]["plus"], .12)
        self.assertAlmostEqual(params["depthPercent"]["value"], 2.25)
        self.assertAlmostEqual(params["depthPercent"]["plus"], .6)
        self.assertEqual(original, (self.output / "AAVSO_TrES-3_b.txt").read_bytes())

    def test_public_attachment_parser_matches_private_results_and_excludes_personal_headers(self):
        report = (self.output / "AAVSO_TrES-3_b.txt").read_text() + "#EMAIL=private@example.test\n#OBSERVER=Private Name\n"
        expected = saved_result(self.root, "TrES-3 b")
        self.assertEqual(report_result(report, None, "TRES-3 b"), expected)
        self.assertNotIn("private", json.dumps(expected).lower())
        self.assertIsNone(report_result(report, None, "TrES-3 c"))
        self.assertIsNone(report_result(report + " " * (5 * 1024 * 1024), None, "TrES-3 b"))

    def test_invalid_utf8_scientific_files_remain_unavailable_without_breaking_the_comparison(self):
        temp = self.output / "temp"; temp.mkdir()
        (temp / "FinalLightCurve_TrES-3_b.csv").write_bytes(b"\xff")
        result = saved_result(self.root, "TrES-3 b")
        self.assertEqual(result["parameters"]["radiusRatio"]["value"], .15)
        self.assertIsNone(result["curve"])
        (self.output / "AAVSO_TrES-3_b.txt").write_bytes(b"\xff")
        self.assertIsNone(saved_result(self.root, "TrES-3 b"))

    def test_public_curve_parser_returns_model_samples_only_and_requires_matching_planet(self):
        text = "# FINAL TIMESERIES OF TrES-3 b\n# BJD_TDB,Orbital Phase,Flux,Uncertainty,Model,Airmass\n1,-.01,.7,.01,1,1.2\n2,0,1.1,.01,.96,1.1\n"
        self.assertEqual(curve_from_text(text, "TRES-3 b"), [{"phase": -.01, "flux": 1}, {"phase": 0, "flux": .96}])
        self.assertIsNone(curve_from_text(text, "TrES-3 c"))
        self.assertIsNone(curve_from_text(text.replace("Model", "Flux"), "TrES-3 b"))
        self.assertIsNone(curve_from_text(None, "TrES-3 b"))

    def test_published_endpoint_requires_worker_auth_and_parses_without_accessing_private_jobs(self):
        from fastapi.testclient import TestClient
        with patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": str(self.root), "EXOPLANET_WORLD_DATA_ROOT": str(self.root / "data")}):
            from app import main
        report = (self.output / "AAVSO_TrES-3_b.txt").read_text() + "#EMAIL=private@example.test\n"
        body = {"planet_name": "TrES-3 b", "report": report, "catalog": False}
        with patch.dict(os.environ, {"EXOPLANET_WORLD_WORKER_TOKEN": "geometry-test-token"}), \
                patch.object(main.store, "get", side_effect=AssertionError("Public parsing must not read private jobs")), \
                patch("app.main.nasa_parameters", return_value=(None, None)) as nasa:
            client = TestClient(main.app)
            self.assertEqual(client.post("/transit-model", json=body).status_code, 401)
            response = client.post("/transit-model", json=body, headers={"Authorization": "Bearer geometry-test-token"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["result"]["parameters"]["radiusRatio"]["value"], .15)
            self.assertNotIn("private", response.text)
            nasa.assert_not_called()
            oversized = {**body, "params": "x" * (128 * 1024 + 1)}
            self.assertEqual(client.post("/transit-model", json=oversized, headers={"Authorization": "Bearer geometry-test-token"}).status_code, 422)

    def test_saved_fit_remains_available_offline_under_its_verified_source_alias(self):
        report = self.output / "AAVSO_TrES-3_b.txt"
        report.write_text(report.read_text().replace("TrES-3 b", "WASP-11 b"))
        (self.root / "planet-identity.json").write_text(json.dumps({"version": 1, "source": "NASA Exoplanet Archive",
            "requested_name": "HATP-10 b", "planet_name": "WASP-11 b"}))
        self.assertEqual(saved_result(self.root, "HAT-P-10 b")["planetName"], "WASP-11 b")
        self.assertIsNone(saved_result(self.root, "HATP-10 c"))

    def test_real_observation_formatting_difference_keeps_the_saved_fit_and_curve(self):
        report = self.output / "AAVSO_TrES-3_b.txt"
        report.write_text(report.read_text().replace("TrES-3 b", "HAT-P-32 b"))
        temp = self.output / "temp"; temp.mkdir()
        curve = temp / "FinalLightCurve_HAT-P-32_b.csv"
        curve.write_text("# FINAL TIMESERIES OF HAT-P-32 b\n# BJD_TDB,Orbital Phase,Flux,Uncertainty,Model,Airmass\n"
                         "2450001,-.02,.7,.01,1,1.2\n2450002,0,1.1,.01,.9655,1.1\n")
        original = report.read_bytes(), curve.read_bytes()
        for name in ("HATP-32 b", "hatp32 b", "HAT_P_32 b"):
            result = saved_result(self.root, name)
            self.assertEqual(result["planetName"], "HAT-P-32 b")
            self.assertEqual(result["parameters"]["radiusRatio"]["value"], .15)
            self.assertEqual(len(result["curve"]), 2)
        self.assertIsNone(saved_result(self.root, "HATP-32 c"))
        self.assertEqual((report.read_bytes(), curve.read_bytes()), original)

    def test_signed_coordinate_identifiers_do_not_match_other_planets(self):
        report = self.output / "AAVSO_TrES-3_b.txt"
        report.write_text(report.read_text().replace("TrES-3 b", "2MASS J123456-123456 b"))
        self.assertIsNotNone(saved_result(self.root, "2MASS J123456-123456 b"))
        self.assertIsNone(saved_result(self.root, "2MASS J123456123456 b"))

    def test_saved_visualizer_results_accept_formatting_across_planet_families(self):
        temp = self.output / "temp"; temp.mkdir()
        curve = temp / "FinalLightCurve_fixture.csv"
        cases = [("wasp12 b", "WASP-12 b"), ("TRES_3 b", "TrES-3 b"),
                 ("Kepler_10 c", "Kepler-10 c"), ("TOI–700 d", "TOI-700 d"),
                 ("CoRoT 2 b", "CoRoT-2 b"), ("K2_31 b", "K2-31 b"),
                 ("WASP77 A b", "WASP-77 A b"),
                 ("2MASS_J123456-123456 b", "2MASS J123456-123456 b")]
        for requested, canonical in cases:
            with self.subTest(requested=requested):
                self.write()
                report = self.output / "AAVSO_TrES-3_b.txt"
                report.write_text(report.read_text().replace("TrES-3 b", canonical))
                curve.write_text(f"# FINAL TIMESERIES OF {canonical}\n# BJD_TDB,Orbital Phase,Flux,Uncertainty,Model,Airmass\n"
                                 "2450001,-.02,.7,.01,1,1.2\n2450002,0,1.1,.01,.9655,1.1\n")
                result = saved_result(self.root, requested)
                self.assertEqual(result["planetName"], canonical)
                self.assertEqual(result["parameters"]["radiusRatio"]["value"], .15)
                self.assertEqual(len(result["curve"]), 2)
                self.assertIsNone(saved_result(self.root, canonical.rsplit(" ", 1)[0] + " z"))
        self.assertIsNone(saved_result(self.root, "2MASS J123456123456 b"))
        self.write()
        report = self.output / "AAVSO_TrES-3_b.txt"
        report.write_text(report.read_text().replace("TrES-3 b", "WASP-77 A b"))
        self.assertIsNone(saved_result(self.root, "WASP77 B b"))

    def test_native_depth_is_not_recomputed_from_a_rounded_radius_ratio(self):
        self.results["Rp/R*"]["value"] = .185; self.write()
        temp = self.output / "temp"; temp.mkdir()
        (temp / "FinalParams_TrES-3_b.json").write_text(json.dumps({"FINAL PLANETARY PARAMETERS": {
            "Transit depth (Rp/Rs)^2": "3.41 +/- 0.59 [%]"}}))
        params = saved_result(self.root, "TrES-3 b")["parameters"]
        self.assertEqual(params["depthPercent"]["value"], 3.41)
        self.assertEqual(params["depthPercent"]["plus"], .59)
        self.assertEqual(params["depthPercent"]["kind"], "derived")

    def test_saved_curve_uses_native_model_and_filter_limb_darkening_without_refitting(self):
        coefficients = [2.029, -3.594, 4.052, -1.487]
        self.priors.update({f"u{i}": {"value": str(value)} for i, value in enumerate(coefficients)})
        self.write()
        report = self.output / "AAVSO_TrES-3_b.txt"
        report.write_text(report.read_text() + "#FILTER=CV\n")
        temp = self.output / "temp"; temp.mkdir()
        curve = temp / "FinalLightCurve_TrES-3_b.csv"
        curve.write_text("# FINAL TIMESERIES OF TrES-3 b\n# BJD_TDB,Orbital Phase,Flux,Uncertainty,Model,Airmass\n"
                         "2450001,0.02,0.7,.01,.998,1.2\n2450000,0,1.1,.01,.96,1.1\n2450002,-.02,.8,.01,.999,1.1\n")
        original = curve.read_bytes()
        result = saved_result(self.root, "TRES-3 b")
        self.assertEqual(result["limbDarkening"], {"law": "claret", "coefficients": coefficients, "filter": "CV"})
        self.assertEqual(result["curve"], [{"phase": -.02, "flux": .999}, {"phase": 0., "flux": .96}, {"phase": .02, "flux": .998}])
        self.assertEqual(curve.read_bytes(), original)

    def test_invalid_native_curve_does_not_hide_fit_values_or_use_diagnostics(self):
        temp = self.output / "temp"; temp.mkdir()
        path = temp / "FinalLightCurve_TrES-3_b.csv"
        header = "# FINAL TIMESERIES OF TrES-3 b\n# BJD_TDB,Orbital Phase,Flux,Uncertainty,Model,Airmass\n"
        diagnostic = self.output / "Diagnostics" / "comp1"; diagnostic.mkdir(parents=True)
        (diagnostic / path.name).write_text(header + "1,0,.8,.1,.9,1\n2,.1,.8,.1,1,1\n")
        for body in [None, header.replace("TrES-3 b", "WASP-2 b"), header + "1,0,.8,.1,nan,1\n",
                     header + "1,0,.8,.1,.9,1\n2,0,.8,.1,.9,1\n",
                     header.replace("Model", "Different column") + "1,0,.8,.1,.9,1\n2,.1,.8,.1,.9,1\n"]:
            if body is not None:
                path.write_text(body)
            result = saved_result(self.root, "TrES-3 b")
            self.assertEqual(result["parameters"]["radiusRatio"]["value"], .15)
            self.assertIsNone(result["curve"])
            self.assertIsNone(result["limbDarkening"])

    def test_wrong_planet_and_missing_results_never_use_radius_priors_as_a_fit(self):
        self.assertIsNone(saved_result(self.root, "WASP-2 b"))
        self.results = {}; self.write()
        params = saved_result(self.root, "TrES-3 b")["parameters"]
        self.assertIsNone(params["radiusRatio"])
        self.assertIsNone(params["inclination"])

    def test_old_reports_fall_back_to_primary_native_results_not_comparison_diagnostics(self):
        self.results = {}; self.write()
        temp = self.output / "temp"; temp.mkdir()
        data = {"FINAL PLANETARY PARAMETERS": {"Ratio of Planet to Stellar Radius (Rp/R*)": ".16 +/- .02", "Orbital Inclination (inc)": "87 +/- .3 ", "Transit Duration (day)": "0.05 +/- 0.005"}}
        (temp / "FinalParams_TrES-3_b.json").write_text(json.dumps(data))
        diagnostic = self.output / "Diagnostics" / "comp1"; diagnostic.mkdir(parents=True)
        (diagnostic / "FinalParams_wrong.json").write_text(json.dumps({"FINAL PLANETARY PARAMETERS": {"Ratio of Planet to Stellar Radius (Rp/R*)": ".5 +/- .01"}}))
        params = saved_result(self.root, "TrES-3 b")["parameters"]
        self.assertEqual(params["radiusRatio"]["value"], .16)
        self.assertAlmostEqual(params["durationHours"]["value"], 1.2)


if __name__ == "__main__":
    unittest.main()
