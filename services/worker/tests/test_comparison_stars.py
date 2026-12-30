import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS

from app.comparison_stars import ComparisonSuggester, band_for_filter, candidate_identity, coordinate, measure_star, query_variables, recommend, saturation_limit
from app.astrometry import plate_solver
from app.models import ComparisonSuggestionRequest, ComparisonDiagnosticsRequest
from app.comparison_diagnostics import cache_key, diagnostics
from app.reference_context import reference_context


class ComparisonStarTests(unittest.TestCase):
    def setUp(self):
        self.data = np.random.default_rng(42).normal(100, 2, (180, 220))
        self.yy, self.xx = np.mgrid[:180, :220]
        self.target = (60, 60)
        self.wcs = WCS(naxis=2)
        self.wcs.wcs.crpix = [110, 90]
        self.wcs.wcs.cdelt = [-.005, .005]
        self.wcs.wcs.crval = [15, 20]
        self.wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        self.header = fits.Header({"DATE-OBS": "2021-06-12T00:00:00", "SATURATE": 5000})

    def star(self, point, amplitude=800, sigma=1.8):
        self.data += amplitude * np.exp(-((self.xx - point[0]) ** 2 + (self.yy - point[1]) ** 2) / (2 * sigma ** 2))

    def candidate(self, point, label):
        sky = self.wcs.pixel_to_world(*point)
        return {"ra": float(sky.ra.deg), "dec": float(sky.dec.deg), "source": "AAVSO", "label": label,
                "sky": sky, "magnitude": 12., "magnitude_band": "V"}

    def test_measurement_rejects_blank_hot_pixels_edges_and_saturation(self):
        self.star((120, 80))
        result = measure_star(self.data, 120, 80, saturation=5000)
        self.assertEqual(result["pixel"], [120, 80])
        self.assertGreater(result["snr"], 25)
        for point in [(10, 10), (80, 120)]:
            with self.assertRaises(ValueError):
                measure_star(self.data, *point, saturation=5000)
        self.data[120, 170] = 3000
        with self.assertRaisesRegex(ValueError, "narrow"):
            measure_star(self.data, 170, 120, saturation=5000)
        self.star((170, 50), amplitude=8000)
        with self.assertRaisesRegex(ValueError, "saturated"):
            measure_star(self.data, 170, 50, saturation=5000)

    def test_microobservatory_linearity_uses_detector_limit_not_fits_storage(self):
        header = fits.Header({"TELESCOP": "Cecilia ", "INSTRUME": "Main", "NAXIS1": 650, "NAXIS2": 500, "BITPIX": 16})
        self.assertEqual(saturation_limit(header), 4095)
        self.star((120, 80), amplitude=4200)
        with self.assertRaisesRegex(ValueError, "saturated"):
            measure_star(self.data, 120, 80, saturation=saturation_limit(header))
        header["SATURATE"] = 3800
        self.assertEqual(saturation_limit(header), 3800)
        del header["SATURATE"]
        header["INSTRUME"] = "Finder"
        self.assertNotEqual(saturation_limit(header), 4095)

    def test_target_is_excluded_but_variable_is_retained_after_good_star(self):
        positions = [self.target, (120, 80), (175, 120)]
        for point in positions:
            self.star(point)
        candidates = [self.candidate(point, name) for point, name in zip(positions, ["target", "good", "variable"])]
        variable = {"RA2000": candidates[-1]["ra"], "Declination2000": candidates[-1]["dec"]}
        vsx = json.dumps({"VSXObjects": {"VSXObject": variable}})
        with patch("app.comparison_stars.query_vsp", return_value=candidates), patch("app.comparison_stars.download", return_value=vsx):
            result = recommend(self.data, self.data, self.header, self.wcs, self.target, "Johnson V", "aavso", Event(), lambda _: None)
        self.assertEqual([star["label"] for star in result["stars"]], ["good", "variable"])
        self.assertEqual(result["stars"][0]["pixel"], [120, 80])
        self.assertEqual({entry["reason"] for entry in result["rejected"]}, {"target position"})
        self.assertIn("Known variable star", result["stars"][1]["reasons"])

    def test_empty_vsx_list_allows_comparison_suggestions(self):
        self.star(self.target)
        self.star((120, 80))
        with patch("app.comparison_stars.query_gaia", return_value=[]), patch("app.comparison_stars.query_vsp", return_value=[]), \
                patch("app.comparison_stars.download", return_value='{"VSXObjects":[]}'):
            result = recommend(self.data, self.data, self.header, self.wcs, self.target, "Cousins R", "hybrid", Event(), lambda _: None)
        self.assertEqual([star["pixel"] for star in result["stars"]], [[120, 80]])
        self.assertFalse(any("VSX lookup failed" in warning for warning in result["warnings"]))

    def test_vsx_lists_and_invalid_response(self):
        center = coordinate(15, 20)
        entries = [{"RA2000": 15, "Declination2000": 20}, {"RA2000": 15.01, "Declination2000": 20}]
        for objects in [entries, {"VSXObject": entries}]:
            with patch("app.comparison_stars.download", return_value=json.dumps({"VSXObjects": objects})):
                self.assertEqual(len(query_variables(center, .1, Event())), 2)
        with patch("app.comparison_stars.download", return_value='{"VSXObjects":null}'), self.assertRaises(ValueError):
            query_variables(center, .1, Event())

    def test_catalog_position_is_retained_with_null_unmeasured_photometry(self):
        self.star(self.target)
        with patch("app.comparison_stars.query_vsp", return_value=[self.candidate((120, 80), "blank")]), patch("app.comparison_stars.query_variables", return_value=[]):
            result = recommend(self.data, self.data, self.header, self.wcs, self.target, "Custom", "aavso", Event(), lambda _: None)
        self.assertEqual(len(result["stars"]), 1)
        self.assertIsNone(result["stars"][0]["snr"])
        self.assertIsNone(result["stars"][0]["fwhm"])
        self.assertIn("no detectable star", result["stars"][0]["reasons"][0])
        self.assertTrue(any("no exact catalog-band" in warning for warning in result["warnings"]))

    def test_gaia_quality_flags_rank_candidates_without_removing_options(self):
        rows = []
        for index, (point, ruwe, variable) in enumerate([(self.target, 1., "NOT_AVAILABLE"), ((120, 80), 1., "NOT_AVAILABLE"), ((175, 120), 2., "NOT_AVAILABLE"), ((170, 50), 1., "VARIABLE")]):
            self.star(point)
            sky = self.wcs.pixel_to_world(*point)
            rows.append({"source_id": str(index), "ra": str(sky.ra.deg), "dec": str(sky.dec.deg),
                "ruwe": str(ruwe), "phot_variable_flag": variable, "phot_g_mean_flux_over_error": "500",
                "phot_g_mean_mag": "12", "bp_rp": "0.8", "pmra": "0", "pmdec": "0", "ref_epoch": "2016"})
        with patch("app.comparison_stars.query_gaia", return_value=rows), patch("app.comparison_stars.query_variables", return_value=[]):
            result = recommend(self.data, self.data, self.header, self.wcs, self.target, "V", "gaia", Event(), lambda _: None)
        self.assertEqual(len(result["stars"]), 3)
        self.assertEqual(result["stars"][0]["pixel"], [120, 80])
        self.assertEqual(result["stars"][0]["magnitude_band"], "Gaia G")
        self.assertEqual(result["target_color"], .8)

    def test_motion_across_ra_zero_keeps_ranking_matches_and_warnings(self):
        self.wcs.wcs.crval = [359.9999, 0.]
        self.wcs.wcs.cdelt = [-.0005, .0005]
        self.header["DATE-OBS"] = "2026-01-01T00:00:00"
        points = [self.target, (108, 90), (175, 120), (170, 50), (70, 130)]
        rows = []
        for index, point in enumerate(points):
            self.star(point)
            sky = self.wcs.pixel_to_world(*point)
            rows.append({"source_id": str(index), "ra": sky.ra.deg, "dec": sky.dec.deg,
                         "ruwe": "1.0", "phot_g_mean_mag": 12., "bp_rp": .8, "phot_g_mean_flux_over_error": 500})
        rows[1].update(ra=(rows[1]["ra"] - 7 / 3600) % 360, pmra=700, pmdec=None, ref_epoch="2016")
        rows[3].update(ruwe="1.5", bp_rp=None, phot_g_mean_flux_over_error="bad", pmra="bad")
        rows[4].update(phot_variable_flag="VARIABLE", phot_g_mean_mag=18.)
        rows.extend([{"source_id": "missing", "ra": ""}, {"source_id": "bad", "ra": 0., "dec": 91.},
                     {"source_id": "notfinite", "ra": 0., "dec": float("nan")}])
        initial = [self.candidate(points[1], "existing")]
        variables = [self.wcs.pixel_to_world(*points[2]), coordinate(float("nan"), 45.)]
        with patch("app.comparison_stars.query_gaia", return_value=rows), \
                patch("app.comparison_stars.query_vsp", return_value=initial), \
                patch("app.comparison_stars.query_variables", return_value=variables):
            result = recommend(self.data, self.data, self.header, self.wcs, self.target, "V", "hybrid", Event(), lambda _: None)
        self.assertEqual([(star["label"], star["pixel"], star["reasons"], star["score"]) for star in result["stars"]], [
            ("existing", [108, 90], ["Passes preview checks"], 1.005),
            ("Gaia 2", [175, 120], ["Known variable star"], -1.214),
            ("Gaia 4", [70, 130], ["Known variable star", "Catalog brightness differs from target"], -1.248),
            ("Gaia 3", [170, 50], ["Gaia astrometric quality flag"], -1.363),
        ])
        self.assertEqual(result["rejected"], [{"label": "Gaia 0", "reason": "target position"}])
        self.assertEqual(result["target_color"], .8)
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("Quality flags are advisory", result["warnings"][0])

    def test_catalog_outage_reports_incomplete_checks_without_accepting_blank_positions(self):
        self.star(self.target)
        with patch("app.comparison_stars.query_gaia", side_effect=ValueError("fixture")), patch("app.comparison_stars.query_vsp", side_effect=ValueError("fixture")), patch("app.comparison_stars.query_variables", side_effect=ValueError("fixture")):
            result = recommend(self.data, self.data, self.header, self.wcs, self.target, "V", "hybrid", Event(), lambda _: None)
        self.assertEqual(result["stars"], [])
        self.assertTrue(any("screening is incomplete" in warning for warning in result["warnings"]))


    def test_image_detections_fill_catalog_gaps_without_accepting_hot_pixels(self):
        self.star(self.target)
        self.star((120, 80))
        self.data[125, 175] = 3000
        with patch("app.comparison_stars.query_gaia", return_value=[]), patch("app.comparison_stars.query_vsp", return_value=[]), patch("app.comparison_stars.query_variables", return_value=[]):
            result = recommend(self.data, self.data, self.header, self.wcs, self.target, "V", "hybrid", Event(), lambda _: None)
        self.assertEqual([star["pixel"] for star in result["stars"]], [[120, 80]])
        self.assertEqual(result["stars"][0]["source"], "Image")
        self.assertTrue(any("without a catalog match" in warning for warning in result["warnings"]))

    def test_weak_but_measurable_star_is_retained_with_advisory(self):
        self.data = np.random.default_rng(42).normal(100, .4, (180, 220))
        self.star(self.target)
        self.star((120, 80), amplitude=18)
        with patch("app.comparison_stars.query_vsp", return_value=[self.candidate((120, 80), "faint")]), patch("app.comparison_stars.query_variables", return_value=[]):
            result = recommend(self.data, self.data, self.header, self.wcs, self.target, "V", "aavso", Event(), lambda _: None)
        self.assertEqual(len(result["stars"]), 1)
        self.assertLess(result["stars"][0]["snr"], 25)
        self.assertTrue(any("advisory" in warning for warning in result["warnings"]))

    def test_fills_ten_slots_including_weak_and_unmeasured_catalog_options(self):
        self.star(self.target)
        positions = [(30 + 28 * (i % 6), 100 + 25 * (i // 6)) for i in range(12)]
        candidates = [self.candidate(point, str(i)) for i, point in enumerate(positions)]
        #do not collapse to one fallback
        self.star(positions[-1])
        candidates += [self.candidate((-10, 50), "outside"), self.candidate(self.target, "target")]
        with patch("app.comparison_stars.query_vsp", return_value=candidates), patch("app.comparison_stars.query_variables", return_value=[]):
            result = recommend(self.data, self.data, self.header, self.wcs, self.target, "Na_D", "aavso", Event(), lambda _: None)
        self.assertEqual(len(result["stars"]), 10)
        self.assertEqual(result["stars"][0]["label"], "11")
        self.assertEqual(len({tuple(star["pixel"]) for star in result["stars"]}), 10)
        self.assertTrue(any(star["snr"] is None for star in result["stars"]))
        self.assertFalse({"target", "outside"} & {star["label"] for star in result["stars"]})

    def test_coordinate_units_and_filters_do_not_relabel_v_as_other_bands(self):
        self.assertAlmostEqual(coordinate("01 00 00", "20 00 00").ra.deg, 15)
        self.assertAlmostEqual(coordinate(15., 20.).ra.deg, 15)
        self.assertEqual(band_for_filter("Johnson V"), "V")
        self.assertEqual(band_for_filter("Cousins R"), "Rc")
        for name in ["Sloan r", "MObs CV", "Custom", "v", "b", "r", "i"]:
            self.assertIsNone(band_for_filter(name))

    def test_catalog_failure_does_not_freeze_empty_results_across_retries(self):
        from app.comparison_stars import reference_candidates, suggestion_outcome
        with tempfile.TemporaryDirectory() as tmp:
            dataset = Path(tmp) / "dataset"
            dataset.mkdir()
            warning = "Gaia lookup failed; Gaia color and quality checks are unavailable."
            partial = {"stars": [{"pixel": [12, 30]}], "warnings": [warning]}
            valid = {"stars": [{"pixel": [87, 61]}], "warnings": []}
            recovered = reference_candidates(dataset, {}, lambda: valid)
            self.assertEqual(recovered, valid)
            stored = next(dataset.parent.glob("plate-solve-candidates-*.json"))
            stored.write_text(json.dumps(partial))
            self.assertEqual(reference_candidates(dataset, {}, lambda: valid), valid)
            self.assertEqual(reference_candidates(dataset, {}, lambda: self.fail("cache missed")), valid)
            self.assertEqual(suggestion_outcome(partial)["state"], "succeeded")
            self.assertEqual(suggestion_outcome({"stars": [], "warnings": [warning]})["state"], "failed")
            self.assertEqual(suggestion_outcome({"stars": [], "warnings": []})["state"], "succeeded")

    def test_unavailable_catalog_reopens_old_empty_suggestions_without_repeating_a_solve(self):
        service = ComparisonSuggester()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                dataset = Path(tmp) / "dataset"
                path = Path(tmp) / "suggestions.json"
                request = ComparisonSuggestionRequest(reference_file="first.fits", revision="1" * 64,
                    planet_name="WASP-12 b", target=self.target, filter_name="V")
                context = {"reference_file": request.reference_file, "revision": request.revision}
                payload = {"stars": [], "warnings": ["AAVSO comparison-star lookup is unavailable."], "state": "succeeded"}
                path.write_text(json.dumps(payload))
                with patch.object(service, "_identity", return_value=(path, None, {"width": 220, "height": 180})), \
                     patch.object(service.executor, "submit") as submit:
                    self.assertEqual(service.status(dataset, context, request)["state"], "failed")
                    self.assertEqual(service.start(dataset, context, request)["state"], "queued")
                    service.start(dataset, context, request)
                    submit.assert_called_once()
        finally:
            service.executor.shutdown()

    def test_cancellation_is_observed_before_measuring_candidates(self):
        event = Event(); event.set()
        with patch("app.comparison_stars.query_vsp", return_value=[self.candidate((120, 80), "star")]), patch("app.comparison_stars.query_variables", return_value=[]):
            with self.assertRaises(InterruptedError):
                recommend(self.data, self.data, self.header, self.wcs, self.target, "V", "aavso", event, lambda _: None)

    def test_cache_depends_on_target_filter_frame_calibration_and_wcs(self):
        with tempfile.TemporaryDirectory() as temporary:
            dataset = Path(temporary) / "dataset"; dataset.mkdir()
            fits.writeto(dataset / "first.fits", self.data)
            fits.writeto(dataset / "second.fits", self.data)
            service = ComparisonSuggester()
            try:
                context = reference_context(dataset, "first.fits")
                wcs_path = plate_solver._path(dataset, context).with_suffix(".fits")
                fits.PrimaryHDU(header=self.wcs.to_header()).writeto(wcs_path)
                solved = {"state": "succeeded", "width": 220, "height": 180, "calibrated": False}
                request = ComparisonSuggestionRequest(reference_file="first.fits", revision=context["revision"], planet_name="WASP-12 b", target=self.target, filter_name="V")
                with patch.object(plate_solver, "status", return_value=solved):
                    original = service._identity(dataset, context, request)[0]
                    exclusions = dataset.parent / "frame-exclusions.json"
                    exclusions.write_text(json.dumps({"revision": context["revision"], "excluded_frames": ["second.fits"]}))
                    self.assertNotEqual(original, service._identity(dataset, context, request)[0])
                    exclusions.unlink()
                    for change in [{"target": (80, 80)}, {"filter_name": "B"}, {"method": "aavso"}, {"planet_name": "WASP-12 c"}]:
                        self.assertNotEqual(original, service._identity(dataset, context, request.model_copy(update=change))[0])
                    with self.assertRaisesRegex(ValueError, "displayed"):
                        service._identity(dataset, context, request.model_copy(update={"calibrated": True}))
                    wcs_path.write_bytes(b"different solution")
                    self.assertNotEqual(original, service._identity(dataset, context, request)[0])
                    with patch.object(service.executor, "submit") as submit:
                        service.start(dataset, context, request)
                        service.start(dataset, context, request)
                        self.assertEqual(submit.call_count, 1)
                        service.cancel_all(dataset)
                        self.assertTrue(all(event.is_set() for event in service.tasks.values()))
            finally:
                service.executor.shutdown(wait=True)

    def test_suggestions_screen_candidates_before_publishing(self):
        with tempfile.TemporaryDirectory() as temporary:
            dataset = Path(temporary) / "dataset"; dataset.mkdir()
            fits.writeto(dataset / "first.fits", self.data)
            wcs_path = Path(temporary) / "solution.fits"
            fits.PrimaryHDU(header=self.wcs.to_header()).writeto(wcs_path)
            output = Path(temporary) / "suggestions.json"
            request = ComparisonSuggestionRequest(reference_file="first.fits", revision="a" * 64,
                planet_name="WASP-12 b", target=self.target, filter_name="V")
            context = {"reference_file": "first.fits", "revision": "a" * 64, "suggestion_excluded_frames": ["excluded.fits"],
                       "candidate_identity": candidate_identity(request, "test-wcs")}
            candidate = {"label": "bad", "pixel": [120, 80]}
            measurements = {"points": [{"stars": [{"flux": 100, "saturated": True}]} for _ in range(10)]}
            check_request = ComparisonDiagnosticsRequest(reference_file=context["reference_file"], revision=context["revision"],
                target=self.target, comparisons=[candidate["pixel"]], excluded_frames=context["suggestion_excluded_frames"])
            identity = check_request.model_dump(mode="json")
            diagnostic_output = Path(temporary) / f"plate-solve-diagnostics-{cache_key(identity)}.json"
            service = ComparisonSuggester()
            observed_progress = []
            def measure(dataset, check, frames, event, progress):
                observed_progress.append(json.loads(output.read_text()))
                for done in (1, 5, 10):
                    progress(done, 10)
                    observed_progress.append(json.loads(output.read_text()))
                return measurements
            try:
                with patch("app.comparison_stars.recommend", return_value={"stars": [candidate], "rejected": [], "warnings": []}), \
                     patch("app.comparison_diagnostics.diagnostics.context", return_value=(diagnostic_output, [{}] * 10, identity)) as context_call, \
                     patch("app.comparison_diagnostics.diagnose", side_effect=measure) as check:
                    service._run(output, dataset, context, request, wcs_path, {"state": "queued"}, Event())
                    self.assertEqual(diagnostics.status(dataset, check_request)["state"], "succeeded")
                    self.assertEqual(diagnostics.start(dataset, check_request)["state"], "succeeded")
                result = json.loads(output.read_text())
                cached = json.loads(diagnostic_output.read_text())
                self.assertEqual(result["state"], "succeeded")
                self.assertEqual(cached["state"], "succeeded")
                self.assertEqual(cached["source"], "suggestions")
                self.assertEqual(cached["request"], identity)
                self.assertEqual(cached["points"], measurements["points"])
                self.assertEqual(len(result["stars"]), 1)
                self.assertEqual(result["rejected"], [])
                self.assertIn("Saturated", result["warnings"][0])
                self.assertEqual(context_call.call_args.args[1].excluded_frames, ["excluded.fits"])
                self.assertEqual([(item['completed_frames'], item['total_frames']) for item in observed_progress], [(0, 10), (1, 10), (5, 10), (10, 10)])
                check.assert_called_once()
            finally:
                service.executor.shutdown(wait=True)

    def test_browser_suggestions_report_retained_frames_and_reuse_shared_measurements(self):
        import importlib.util
        from app.reference_context import review_revision
        from app.frame_exclusions import save_exclusions
        from app.comparison_diagnostics import diagnose
        engine_path = Path(__file__).resolve().parents[3] / "services/browser_runner/engine.py"
        spec = importlib.util.spec_from_file_location("comparison_browser_engine", engine_path)
        engine = importlib.util.module_from_spec(spec); spec.loader.exec_module(engine)
        self.star(self.target); self.star((120,80)); self.star((170,120))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); dataset = root / "dataset"; dataset.mkdir()
            frames = []
            header = self.header.copy(); header.update(self.wcs.to_header())
            for index in range(3):
                name = f"frame{index}.fits"; fits.writeto(dataset/name,self.data,header)
                frames.append({"path":name,"width":220,"height":180,"error":None,"observed_at":f"2021-06-12T00:0{index}:00"})
            review = {"frames":frames}; (root/"observation-review.json").write_text(json.dumps(review))
            revision = review_revision(review); save_exclusions(root,review,revision,["frame1.fits"])
            request = {"reference_file":"frame0.fits","revision":revision,"target":list(self.target),"planet_name":"WASP-12 b","filter_name":"V","calibrated":False,"method":"hybrid"}
            stars = [{"label":str(i),"pixel":list(point),"source":"Image","reasons":[]} for i,point in enumerate([(120,80),(170,120)])]
            progress = []; engine.emit_callback = lambda message: progress.append(json.loads(message))
            with patch.object(engine,"reference_wcs",return_value=(self.wcs,None)), patch("app.comparison_stars.recommend",return_value={"stars":stars,"warnings":[],"rejected":[]}) as recommend, patch("app.comparison_diagnostics.diagnose",wraps=diagnose) as measure:
                result = engine.suggestions(root,request)
                self.assertEqual(result["state"],"succeeded")
                self.assertEqual([(p["completed"],p["total"]) for p in progress if "completed" in p],[(0,2),(1,2),(2,2)])
                check = {"reference_file":request["reference_file"],"revision":revision,"target":request["target"],"comparisons":[stars[0]["pixel"]],"excluded_frames":["frame1.fits"]}
                cached = engine.diagnostics_status(root,check)
                self.assertEqual(cached["state"],"succeeded"); self.assertEqual(cached["source"],"suggestions")
                self.assertEqual(cached["completed_frames"],2)
                self.assertEqual([point["file"] for point in cached["points"]],["frame0.fits","frame2.fits"])
                save_exclusions(root,review,revision,["frame1.fits","frame2.fits"])
                engine.suggestions(root,request)
                check["excluded_frames"].append("frame2.fits")
                self.assertEqual(engine.diagnostics_status(root,check)["total_frames"],1)
                recommend.assert_called_once()
                measure.assert_called_once()
                engine.suggestions(root,{**request, "filter_name": "B"})
                self.assertEqual(recommend.call_count, 2)
                measure.assert_called_once()
                outage = {"stars": [], "warnings": ["Gaia lookup failed; Gaia color and quality checks are unavailable."]}
                recommend.side_effect = [outage, {"stars": stars, "warnings": [], "rejected": []}]
                different = {**request, "filter_name": "I"}
                self.assertEqual(engine.suggestions(root, different)["state"], "failed")
                self.assertEqual(engine.suggestions(root, different)["state"], "succeeded")
                self.assertEqual(recommend.call_count, 4)
                measure.assert_called_once()


class ImagePeakTests(unittest.TestCase):
    def test_sparse_peak_order_matches_full_filter_on_each_detector(self):
        from scipy.ndimage import maximum_filter
        from app.comparison_stars import _brightest_image_peaks
        rng = np.random.default_rng(42)
        for dtype in (np.float64, np.uint16, np.float32):
            data = np.rint(rng.normal(100., 2., (540, 640))).astype(dtype)
            data[::9, ::10] = 500
            data[::17, ::23] = 600
            data[::27, 319:321] = [700, 900]
            data[88:96, 190:198] = 800
            if data.dtype.kind == "f":
                data[::31, ::7] = np.nan
                data[::59, 1::17] = np.inf
                data[::67, 1::11] = -np.inf
            before = data.copy()
            for left, right in ((0, 640), (0, 320), (320, 640)):
                finite = np.isfinite(data)
                finite[:, :left] = finite[:, right:] = False
                pixels = np.where(finite, data, -np.inf)
                sky = float(np.median(data[finite]))
                noise = max(.01, float(1.4826 * np.median(np.abs(data[finite] - sky))))
                peaks = np.argwhere((pixels == maximum_filter(pixels, size=9)) & (pixels > sky + 5 * noise))
                order = sorted(peaks, key=lambda point: pixels[tuple(point)], reverse=True)[:100]
                expected = [(int(x), int(y)) for y, x in order]
                self.assertEqual(_brightest_image_peaks(data, left, right, Event()), expected)
            np.testing.assert_array_equal(data, before)

    def test_dense_plateaus_blank_fields_and_cancellation(self):
        from app.comparison_stars import _brightest_image_peaks
        data = np.zeros((900, 1000))
        data[300:, :500] = 200
        self.assertEqual(_brightest_image_peaks(data, 0, 1000, Event()), [(x, 300) for x in range(100)])
        blank = np.full((80, 100), np.nan)
        self.assertEqual(_brightest_image_peaks(blank, 0, 100, Event()), [])
        event = Event()
        event.set()
        with self.assertRaises(InterruptedError):
            _brightest_image_peaks(data, 0, 1000, event)


if __name__ == "__main__":
    unittest.main()


class GaiaMirrorTests(unittest.TestCase):
    columns = ("source_id,ra,dec,phot_g_mean_mag,bp_rp,ruwe,phot_g_mean_flux_over_error,phot_variable_flag,"
               "pmra,pmdec,ref_epoch\n")
    star = "2801541166419139840,10.5,20.5,12.3,,,65,NOT_AVAILABLE,-3.5,1.25,2016.0\n"
    table = columns + star

    def setUp(self):
        from app import comparison_stars
        self.center = coordinate(10.5, 20.5)
        comparison_stars._gaia_failures.clear()
        comparison_stars._gaia_queries.clear()
        self.addCleanup(comparison_stars._gaia_queries.clear)
        self.addCleanup(comparison_stars._gaia_failures.clear)

    def test_a_gaia_archive_that_did_not_answer_is_asked_last_for_ten_minutes(self):
        from astropy.coordinates import SkyCoord
        import astropy.units as u
        import requests
        from app import comparison_stars
        first, second, third = comparison_stars.GAIA
        asked = []
        def download(endpoint, **_):
            asked.append(endpoint)
            if endpoint == first:
                raise requests.Timeout("no answer")
            return self.table
        with patch.object(comparison_stars, "download", side_effect=download):
            comparison_stars.query_gaia(SkyCoord(10.5, 20.5, unit=u.deg), .1, Event())
            comparison_stars.query_gaia(SkyCoord(10.5, 20.5, unit=u.deg), .2, Event())
        self.assertEqual(asked, [first, second, second])
        later = comparison_stars.time.monotonic() + comparison_stars.GAIA_FAILURE_PAUSE + 1
        self.assertEqual(comparison_stars.gaia_endpoints(later), [first, second, third])

    def test_irsa_uses_same_dr3_field_and_shares_verified_results(self):
        import requests
        from app import comparison_stars as stars
        with patch.object(stars, "download", side_effect=[requests.Timeout(), self.table]) as ask:
            rows = stars.query_gaia(self.center, .1, Event(), deep=True)
            self.assertEqual(stars.query_gaia(self.center, .1, Event(), deep=True), rows)
        primary, mirror = ask.call_args_list
        self.assertEqual(mirror.args[0], "https://irsa.ipac.caltech.edu/TAP/sync")
        original = primary.kwargs["data"]
        self.assertIn("phot_g_mean_mag<21", original["QUERY"])
        self.assertEqual(mirror.kwargs["data"], {**original, "QUERY": original["QUERY"].replace(
            "gaiadr3.gaia_source", "gaia_dr3_source")})

    def test_bad_irsa_reply_preserves_last_mirror_and_original_query(self):
        from app import comparison_stars as stars
        with patch.object(stars, "download", side_effect=[ValueError(), "offline", self.table]) as ask:
            rows = stars.query_gaia(self.center, .1, Event())
        self.assertEqual([call.args[0] for call in ask.call_args_list], list(stars.GAIA))
        self.assertEqual(ask.call_args_list[-1].kwargs["data"], ask.call_args_list[0].kwargs["data"])
        self.assertEqual(rows[0]["pmra"], "-3.5")

    def test_a_mirror_reply_that_is_not_csv_falls_through_to_the_next_mirror(self):
        from astropy.coordinates import SkyCoord
        import astropy.units as u
        from app import comparison_stars
        #field longer than csv limit
        replies = [self.columns + '"' + "x" * 200_000, self.table]
        with patch.object(comparison_stars, "download", side_effect=replies) as download:
            rows = comparison_stars.query_gaia(SkyCoord(10.5, 20.5, unit=u.deg), .1, Event())
        self.assertEqual(download.call_count, 2)
        self.assertEqual(rows, [dict(zip(self.columns.strip().split(","), self.star.strip().split(",")))])

    def test_error_pages_and_corrupt_rows_are_not_empty_fields(self):
        from app import comparison_stars as stars
        for result in ("", "<html>Maintenance</html>", "ERROR", "source_id,ra,dec\n",
                       self.table.replace("pmra", "pmdec"), self.table + "incomplete\n",
                       self.columns + '"unclosed', self.columns + "," * 10 + "\n",
                       self.table.replace("10.5", "NaN"), self.table.replace("10.5", "360"),
                       self.table.replace("20.5", "-91"), self.table.replace("12.3", "inf"),
                       self.table.replace("2801541166419139840", "invalid"), self.columns + self.star * 2001):
            with self.subTest(result=result[:128]), patch.object(stars, "download", return_value=result) as ask:
                with self.assertRaisesRegex(ValueError, "lookup is unavailable"):
                    stars.query_gaia(self.center, .1, Event())
                self.assertEqual(ask.call_count, len(stars.GAIA))
                self.assertFalse(stars._gaia_queries)

    def test_header_only_is_a_valid_empty_field_but_not_cached(self):
        from app import comparison_stars as stars
        replies = [self.columns, "\ufeff" + self.columns.upper() + self.star]
        with patch.object(stars, "download", side_effect=replies) as ask:
            self.assertEqual(stars.query_gaia(self.center, .1, Event()), [])
            self.assertFalse(stars._gaia_failures)
            rows = stars.query_gaia(self.center, .1, Event())
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(rows[0]["pmra"], "-3.5")
        self.assertEqual(rows[0]["ruwe"], "")

    def test_only_identical_verified_queries_are_reused_for_ten_minutes(self):
        from app import comparison_stars as stars
        with patch.object(stars, "download", return_value=self.table) as ask, \
                patch.object(stars.time, "monotonic", return_value=100.) as now:
            rows = stars.query_gaia(self.center, .1, Event())
            rows[0].update(ra="0", pmra="0")
            again = stars.query_gaia(self.center, .1, Event())
            self.assertEqual((again[0]["ra"], again[0]["pmra"]), ("10.5", "-3.5"))
            self.assertEqual(ask.call_count, 1)
            stars.query_gaia(self.center, .1, Event(), deep=True)
            stars.query_gaia(self.center, .2, Event())
            stars.query_gaia(coordinate(10.51, 20.5), .1, Event())
            self.assertEqual(ask.call_count, 4)
            now.return_value += stars.GAIA_CACHE_SECONDS
            stars.query_gaia(self.center, .1, Event())
            self.assertEqual(ask.call_count, 5)
            stars.query_gaia(self.center, .3, Event())
            self.assertEqual(len(stars._gaia_queries), stars.GAIA_CACHE_FIELDS)
            stars.query_gaia(self.center, .1, Event(), deep=True)
            self.assertEqual(ask.call_count, 7)

    def test_large_verified_fields_bypass_cache(self):
        from app import comparison_stars as stars
        with patch.object(stars, "GAIA_CACHE_BYTES", len(self.table) - 1), patch.object(stars, "download", return_value=self.table):
            self.assertEqual(len(stars.query_gaia(self.center, .1, Event())), 1)
            self.assertFalse(stars._gaia_queries)

    def test_cancellation_does_not_retry_or_mark_the_mirror_down(self):
        from app import comparison_stars as stars
        event = Event()

        def cancel(*args, **kwargs):
            event.set()
            return self.table

        with patch.object(stars, "download", side_effect=cancel) as ask, self.assertRaises(InterruptedError):
            stars.query_gaia(self.center, .1, event)
        self.assertEqual(ask.call_count, 1)
        self.assertFalse(stars._gaia_queries)
        self.assertFalse(stars._gaia_failures)
        with patch.object(stars, "download", return_value=self.table) as ask:
            stars.query_gaia(self.center, .1, Event())
            with self.assertRaises(InterruptedError):
                stars.query_gaia(self.center, .1, event)
            self.assertEqual(ask.call_count, 1)

    def test_download_refuses_partial_or_oversized_responses(self):
        from app import comparison_stars as stars
        with patch.object(stars.requests, "request") as request:
            response = request.return_value.__enter__.return_value
            response.status_code = 206
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                stars.download(stars.GAIA[0], event=Event())
            response.status_code, response.headers = 200, {"Content-Length": str(stars.CATALOG_LIMIT + 1)}
            with self.assertRaisesRegex(ValueError, "exceeds"):
                stars.download(stars.GAIA[0], event=Event())
            response.iter_content.assert_not_called()
            response.headers = {}
            response.iter_content.return_value = [b"\xef\xbb\xbf", b"example"]
            self.assertEqual(stars.download(stars.GAIA[0], event=Event()), "example")
            for headers in ({"Content-Length": "20"}, {"Content-Length": "20", "Content-Encoding": "identity"},
                            {"Content-Range": "bytes 0-9/20"}):
                response.headers = headers
                with self.assertRaisesRegex(ValueError, "Incomplete"):
                    stars.download(stars.GAIA[0], event=Event())
            response.headers = {"Content-Encoding": "gzip", "Content-Length": "20"}
            self.assertEqual(stars.download(stars.GAIA[0], event=Event()), "example")
            response.headers = {}
            with patch.object(stars, "CATALOG_LIMIT", 8), self.assertRaisesRegex(ValueError, "exceeds"):
                stars.download(stars.GAIA[0], event=Event())
