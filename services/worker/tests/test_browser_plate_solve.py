import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from fastapi.testclient import TestClient

from app import browser_plate_solve as solver
from app.astrometry import plate_solver


def image_bytes(width=80, height=60):
    pixels = np.arange(width * height, dtype=np.float32).reshape(height, width)
    buffer = io.BytesIO()
    fits.PrimaryHDU(pixels, header=fits.Header({"OBSERVER": "private", "API_KEY": "secret"})).writeto(buffer)
    return buffer.getvalue()


def solution_bytes(width=80, height=60):
    wcs = WCS(naxis=2)
    wcs.wcs.crpix = [40.5, 30.5]
    wcs.wcs.cdelt = [-.005, .005]
    wcs.wcs.crval = [15, 20]
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    header = wcs.to_header()
    header["IMAGEW"], header["IMAGEH"] = width, height
    buffer = io.BytesIO()
    fits.PrimaryHDU(header=header).writeto(buffer)
    return buffer.getvalue()


class BrowserPlateSolveTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.environment = patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": str(self.root), "EXOPLANET_WORLD_WORKER_TOKEN": "test-solve-token"})
        self.environment.start()
        self.job = uuid4()
        self.context = {"attempt": str(uuid4()), "reference_file": "science/frame.fits", "revision": "a" * 64,
                        "planet_name": "WASP-12 b", "calibrated": False, "solver": "auto",
                        "hints": {"scale_est": 18., "center_ra": 15., "center_dec": 20.}}

    def tearDown(self):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with plate_solver.lock:
                events = [event for path, event in plate_solver.tasks.items() if self.root in path.parents]
            if not events:
                break
            for event in events:
                event.set()
            time.sleep(.01)
        self.environment.stop()
        self.temporary.cleanup()

    def wait(self, request):
        for _ in range(200):
            result = solver.status(self.job, request)
            if result["state"] not in {"queued", "solving", "uploading"}:
                return result
            time.sleep(.01)
        self.fail("Plate-solving task did not finish")

    def test_stop_before_upload_arrives_prevents_start_and_allows_a_new_request(self):
        request = solver.BrowserSolveRequest(**self.context, request_id=uuid4())
        solver.cancel(self.job, request)
        with patch.object(solver.astap, "configuration", return_value=None), \
                patch.object(solver.local_astrometry, "configuration", return_value=(Path("/solver"), self.root)), \
                patch.object(solver.local_astrometry, "solve", return_value=solution_bytes()) as native:
            self.assertEqual(solver.start(self.job, request, image_bytes())["state"], "cancelled")
            native.assert_not_called()
            retry = request.model_copy(update={"request_id": uuid4()})
            solver.start(self.job, retry, image_bytes())
            self.assertEqual(self.wait(retry)["state"], "succeeded")
            self.assertEqual(solver.cancel(self.job, request)["state"], "succeeded")
            native.assert_called_once()

    def test_stale_stop_does_not_interrupt_a_newer_running_request(self):
        from threading import Event
        started, release = Event(), Event()
        request = solver.BrowserSolveRequest(**self.context, request_id=uuid4())
        def native(*args, **kwargs):
            started.set()
            release.wait(2)
            return solution_bytes()
        with patch.object(solver.astap, "configuration", return_value=None), \
                patch.object(solver.local_astrometry, "configuration", return_value=(Path("/solver"), self.root)), \
                patch.object(solver.local_astrometry, "solve", side_effect=native):
            solver.start(self.job, request, image_bytes())
            self.assertTrue(started.wait(2))
            stale = request.model_copy(update={"request_id": uuid4()})
            self.assertEqual(solver.cancel(self.job, stale)["state"], "solving")
            self.assertFalse(plate_solver.tasks[solver.solve_path(self.job, request)].is_set())
            release.set()
            self.assertEqual(self.wait(request)["state"], "succeeded")
            self.assertEqual(solver.start(self.job, stale, image_bytes())["state"], "cancelled")

    def test_pixels_keep_geometry_and_headers_are_stripped_before_native_solving(self):
        request = solver.BrowserSolveRequest(**self.context)
        captured = []
        def native(content, *_args, **_kwargs):
            captured.append(content)
            return solution_bytes()
        with patch.object(solver.astap, "configuration", return_value=None), patch.object(solver.local_astrometry, "configuration", return_value=(Path("/solver"), self.root)), patch.object(solver.local_astrometry, "solve", side_effect=native):
            solver.start(self.job, request, image_bytes())
            result = self.wait(request)
        self.assertEqual(result["state"], "succeeded", result)
        self.assertEqual(result["execution_location"], "server")
        self.assertEqual(result["wcs_sha256"], hashlib.sha256(result["wcs_header"].encode()).hexdigest())
        with fits.open(io.BytesIO(captured[0])) as hdul:
            self.assertNotIn("OBSERVER", hdul[0].header)
            self.assertNotIn("API_KEY", hdul[0].header)
            np.testing.assert_array_equal(hdul[0].data, np.arange(4800).reshape(60, 80))
        self.assertEqual([file.suffix for file in self.root.rglob("*") if file.is_file()], [".json"])

    def test_failed_solve_has_no_online_fallback_and_other_attempts_cannot_read_it(self):
        request = solver.BrowserSolveRequest(**self.context)
        with patch.object(solver.astap, "configuration", return_value=None), patch.object(solver.local_astrometry, "configuration", return_value=(Path("/solver"), self.root)), patch.object(solver.local_astrometry, "solve", side_effect=solver.local_astrometry.LocalAstrometryError("No matching star field")):
            solver.start(self.job, request, image_bytes())
            result = self.wait(request)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["message"], "No matching star field")
        self.assertEqual(solver.status(self.job, request.model_copy(update={"attempt": uuid4()}))["state"], "idle")

    def test_soi_fallback_uses_only_matching_server_science_metadata(self):
        from app import noirlab
        files = [{"id": f"{i:032x}", "role": role, "observed_at": "2010-10-10T03:52:24.400Z",
                  "filename": noirlab.filename(f"{i:032x}"), "url": noirlab.retrieve_url(f"{i:032x}")}
                 for i, role in enumerate(["science"] * 10 + ["bias", "flat"])]
        archive = {"provider": "noirlab", "layout": "soi-568", "files": files,
                   "id": noirlab.run_id(item["id"] for item in files[:10])}
        request = solver.BrowserSolveRequest(**{**self.context, "reference_file": "science/" + files[0]["filename"]})
        path = solver.solve_path(self.job, request)
        source = self.root / str(self.job) / noirlab.MANIFEST
        source.parent.mkdir()
        source.write_text(json.dumps(archive))
        context = solver._soi_context(path, request, 2048, 2028)
        self.assertEqual(context["NLLAYOUT"], "soi-568")
        self.assertEqual(context["DATE-OBS"], files[0]["observed_at"])
        self.assertEqual(context["PIXSCALE"], .154)
        path.parent.mkdir()
        previous = {"state": "failed", "requested_solver": "auto", "width": 2048, "height": 2028}
        obsolete = ({}, {"soi_attempted": True}, {"soi_attempted": 2})
        for change in (*obsolete, {"state": "cancelled"}, {"state": "succeeded"}, {"requested_solver": "astap"},
                       {"requested_solver": "local-astrometry.net"}, {"soi_attempted": solver.SOI_MATCH_REVISION},
                       {"soi_attempted": solver.SOI_MATCH_REVISION + 1}, {"width": 1000}):
            saved = {**previous, **change}
            path.write_text(json.dumps(saved))
            self.assertEqual(solver.status(self.job, request).get("superseded", False), change in obsolete)
            self.assertEqual(json.loads(path.read_text()), saved)
        self.assertIsNone(solver._soi_context(path, request, 1024, 1024))
        for change in ({"solver": "astap"}, {"reference_file": "science/" + files[-1]["filename"]},
                       {"reference_file": "science/../" + files[0]["filename"]}):
            self.assertIsNone(solver._soi_context(path, request.model_copy(update=change), 2048, 2028))
        with patch("app.guided_astrometry.solve", return_value=(fits.Header({"WCSNAME": "SOI-LEFT"}), {"matched_stars": 16})), \
                patch.object(solver.local_astrometry, "solve") as native:
            from threading import Event
            solver._run(path, {"width": 2048, "height": 2028, "solver": "local-astrometry.net"},
                        image_bytes(), request, Event())
            saved = json.loads(path.read_text())
            self.assertEqual(saved["solver"], "gaia-pattern")
            self.assertEqual(saved["soi_attempted"], solver.SOI_MATCH_REVISION)
            self.assertEqual(saved["state"], "succeeded")
            native.assert_not_called()

    def test_catalog_outage_does_not_turn_an_unmatched_soi_field_into_bad_data(self):
        from threading import Event
        from app.comparison_stars import GaiaUnavailable
        from app.guided_astrometry import NoGuidedSolution

        request = solver.BrowserSolveRequest(**self.context)
        path = solver.solve_path(self.job, request)
        path.parent.mkdir()
        mismatch = "Local Astrometry.net could not match this star field."
        for issue, fallback, expected in (
            (GaiaUnavailable(), None, "Gaia catalog lookup is unavailable. Try again shortly."),
            (NoGuidedSolution(), None, mismatch),
            (GaiaUnavailable(), solution_bytes(), None),
        ):
            with patch.object(solver, "_soi_context", return_value={}), \
                    patch("app.guided_astrometry.solve", side_effect=issue), \
                    patch.object(solver.local_astrometry, "solve", return_value=fallback,
                                 side_effect=None if fallback else solver.local_astrometry.LocalAstrometryError(mismatch)):
                solver._run(path, {"width": 2048, "height": 2028, "solver": "local-astrometry.net"},
                            image_bytes(), request, Event())
                saved = json.loads(path.read_text())
                self.assertEqual(saved["state"], "failed" if expected else "succeeded")
                if expected:
                    self.assertEqual(saved["message"], expected)

    def test_only_automatic_noirlab_solves_with_confirmed_pointing_avoid_blind_search(self):
        reference = "science/noirlab-" + "a" * 32 + ".fits.fz"
        request = solver.BrowserSolveRequest(**{**self.context, "reference_file": reference})
        with patch.object(solver.astap, "configuration", return_value=None), \
                patch.object(solver.local_astrometry, "configuration", return_value=(Path("/solver"), self.root)), \
                patch("app.archive_host_positions.position", return_value=(15.001, 20.)) as position, \
                patch.object(solver.local_astrometry, "solve", return_value=solution_bytes()) as native:
            solver.start(self.job, request, image_bytes())
            self.assertEqual(self.wait(request)["state"], "succeeded")
            self.assertFalse(native.call_args.kwargs["allow_blind"])
            position.assert_called_once_with("wasp12")
            for change in ({"solver": "local-astrometry.net"}, {"reference_file": "science/frame.fits"},
                           {"hints": {"scale_est": .154}}, {"hints": {**request.hints, "radius": 180}}):
                self.assertFalse(solver._confirmed_archive_pointing(request.model_copy(update=change)))
            for target in (None, (19., 20.)):
                position.return_value = target
                self.assertFalse(solver._confirmed_archive_pointing(request))

    def test_missing_header_position_uses_verified_planet_coordinates_for_native_solver(self):
        request = solver.BrowserSolveRequest(**{**self.context, "hints": {"scale_est": 18.}})
        received = []
        def native(_content, _root, _width, _height, hints, _event, _progress, **_kwargs):
            received.append(hints)
            return solution_bytes()
        with patch.object(solver.astap, "configuration", return_value=None), \
                patch.object(solver.local_astrometry, "configuration", return_value=(Path("/solver"), self.root)), \
                patch.object(solver, "resolve_planet_coordinates", return_value={"ra": 123., "dec": -4.}) as resolve, \
                patch.object(solver.local_astrometry, "solve", side_effect=native):
            solver.start(self.job, request, image_bytes())
            result = self.wait(request)
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(received, [{"scale_est": 18., "center_ra": 123., "center_dec": -4., "radius": 2.}])
        resolve.assert_called_once_with("WASP-12 b", timeout_seconds=8)

    def test_authenticated_api_bounds_images_binds_context_and_cancels_native_work(self):
        from app import main
        self.enterContext(patch.object(main, "store", main.JobStore()))
        client = TestClient(main.app)
        path = f"/browser/jobs/{self.job}/solve?context=" + json.dumps(self.context)
        headers = {"Authorization": "Bearer test-solve-token", "Content-Type": "application/fits"}
        self.assertEqual(client.get(path).status_code, 401)
        self.assertEqual(client.post(path, headers={**headers, "Content-Type": "application/zip"}, content=b"zip").status_code, 415)
        def native(_content, _root, _width, _height, _hints, event, _progress, **_kwargs):
            if event.wait(3):
                raise InterruptedError
            return solution_bytes()
        with patch.object(solver.astap, "configuration", return_value=None), patch.object(solver.local_astrometry, "configuration", return_value=(Path("/solver"), self.root)), patch.object(solver.local_astrometry, "solve", side_effect=native):
            with patch.object(solver, "MAX_IMAGE_BYTES", 10):
                self.assertEqual(client.post(path, headers=headers, content=b"x" * 11).status_code, 413)
            self.assertEqual(client.post(path, headers=headers, content=b"not fits").status_code, 422)
            response = client.post(path, headers=headers, content=image_bytes())
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["cache-control"], "private, no-store")
            stopped = client.delete(path, headers=headers)
            self.assertEqual(stopped.json()["state"], "cancelled")
            self.assertNotIn("wcs_header", stopped.json())
        with self.assertRaises(ValueError):
            solver.BrowserSolveRequest(**{**self.context, "api_key": "never-forward-online-credentials"})
        with self.assertRaises(ValueError):
            header = fits.Header({"SIMPLE": True, "BITPIX": -32, "NAXIS": 2, "NAXIS1": 4097, "NAXIS2": 4097})
            solver._image(header.tostring().encode())

    def test_browser_applies_only_matching_wcs_and_uses_it_for_catalog_scoring(self):
        spec = importlib.util.spec_from_file_location("browser_test_engine", Path(__file__).resolve().parents[2] / "browser_runner" / "engine.py")
        engine = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(engine)
        reference = {"reference_file": "science/frame.fits", "revision": "a" * 64}
        request = {**self.context, "revision": reference["revision"]}
        pixels = np.arange(4800, dtype=np.float32).reshape(60, 80)
        with fits.open(io.BytesIO(solution_bytes())) as hdul:
            header_text = hdul[0].header.tostring()
        result = {"state": "succeeded", "reference_file": reference["reference_file"], "frame_review_revision": reference["revision"],
                  "planet_name": request["planet_name"], "calibrated": False, "solver": "local-astrometry.net",
                  "width": 80, "height": 60, "wcs_header": header_text, "wcs_sha256": hashlib.sha256(header_text.encode()).hexdigest()}
        with patch.object(engine, "_reference_image", return_value=(reference, pixels, fits.Header())), patch.object(engine, "chart", return_value={"ra": 15, "dec": 20}):
            for change in ({"width": 79}, {"calibrated": True}, {"frame_review_revision": "b" * 64}, {"planet_name": "WASP-18 b"}, {"wcs_sha256": "b" * 64}):
                with self.assertRaises(ValueError):
                    engine.adopt_solve(self.root, {**request, "solution": {**result, **change}})
            projected = engine.adopt_solve(self.root, {**request, "solution": result})
            self.assertEqual(projected["solver"], "local-astrometry.net")
            np.testing.assert_allclose(projected["markers"][0]["pixel"], [39.5, 29.5], atol=1e-6)
            self.assertEqual(projected["chart_projection_version"], 4)
            raw, _ = engine.reference_wcs(self.root, reference, False, fits.Header())
            calibrated, _ = engine.reference_wcs(self.root, reference, True, fits.Header())
            self.assertTrue(raw.has_celestial)
            self.assertFalse(calibrated.has_celestial)
        #missing wcs uses returned transform
        with patch("app.reference_context.reference_context", return_value=reference), patch("app.calibration.read_image", return_value=(pixels, fits.Header())), patch("app.comparison_stars.recommend", return_value={"stars": []}) as recommend:
            engine.suggestions(self.root, {**request, "target": [40, 30], "filter_name": "V", "method": "hybrid"})
            self.assertTrue(recommend.call_args.args[3].has_celestial)

    def test_browser_diagnostics_reports_zero_before_measurement_and_matching_final_counts(self):
        spec = importlib.util.spec_from_file_location("browser_progress_engine", Path(__file__).resolve().parents[2] / "browser_runner" / "engine.py")
        engine = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(engine)
        from app.reference_context import review_revision
        frames = [{"path": name, "width": 80, "height": 60, "error": None} for name in ("science/frame.fits", "excluded.fits")]
        (self.root / "dataset/science").mkdir(parents=True)
        for frame in frames:
            (self.root / "dataset" / frame["path"]).write_bytes(image_bytes())
        (self.root / "observation-review.json").write_text(json.dumps({"frames": frames}))
        events = []
        def diagnose(_dataset, _request, selected, _event, progress):
            self.assertEqual(selected, frames[:1])
            self.assertEqual(events[-1], {"completed": 0, "total": 1, "message": "Measuring comparison stars: 0 of 1"})
            progress(1, 1)
            return {"stars": []}
        request = {"reference_file": "science/frame.fits", "revision": review_revision({"frames": frames}),
                   "target": [20, 20], "comparisons": [[40, 30]], "excluded_frames": ["excluded.fits"]}
        with patch.object(engine, "emit", side_effect=lambda **event: events.append(event)), patch("app.comparison_diagnostics.diagnose", side_effect=diagnose):
            result = engine.diagnostics(self.root, request)
        self.assertEqual(result["completed_frames"], 1)
        self.assertEqual(result["total_frames"], 1)
        self.assertEqual(events[-1]["completed"], 1)

    def test_a_verified_solve_applies_to_the_other_image_version_with_the_same_pixels(self):
        spec = importlib.util.spec_from_file_location("browser_test_engine_versions", Path(__file__).resolve().parents[2] / "browser_runner" / "engine.py")
        engine = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(engine)
        reference = {"reference_file": "science/frame.fits", "revision": "a" * 64}
        request = {**self.context, "revision": reference["revision"]}
        pixels = np.arange(4800, dtype=np.float32).reshape(60, 80)
        with fits.open(io.BytesIO(solution_bytes())) as hdul:
            header_text = hdul[0].header.tostring()
        result = {"state": "succeeded", "reference_file": reference["reference_file"], "frame_review_revision": reference["revision"],
                  "planet_name": request["planet_name"], "calibrated": False, "solver": "gaia-pattern", "geometry_preserved": True,
                  "width": 80, "height": 60, "wcs_header": header_text, "wcs_sha256": hashlib.sha256(header_text.encode()).hexdigest()}
        with patch.object(engine, "_reference_image", return_value=(reference, pixels, fits.Header())), patch.object(engine, "chart", return_value={"ra": 15, "dec": 20}):
            engine.adopt_solve(self.root, {**request, "solution": result})
            calibrated, saved = engine.reference_wcs(self.root, reference, True, fits.Header(), pixels.shape)
            self.assertTrue(calibrated.has_celestial)
            self.assertIs(saved["calibrated"], True)
            shown = engine.solve(self.root, {**request, "calibrated": True})
            self.assertEqual((shown["state"], shown["solver"], shown["calibrated"]), ("succeeded", "gaia-pattern", True))
            self.assertEqual(shown["wcs_sha256"], result["wcs_sha256"], "The same verified transform, not a new solve")
            self.assertFalse(engine.reference_wcs(self.root, reference, True, fits.Header(), (61, 80))[0].has_celestial,
                             "Different pixel dimensions never reuse a solve")
        unverified = Path(tempfile.mkdtemp(dir=self.root))
        with patch.object(engine, "_reference_image", return_value=(reference, pixels, fits.Header())), patch.object(engine, "chart", return_value={"ra": 15, "dec": 20}):
            engine.adopt_solve(unverified, {**request, "solution": {key: value for key, value in result.items() if key != "geometry_preserved"}})
            self.assertFalse(engine.reference_wcs(unverified, reference, True, fits.Header(), pixels.shape)[0].has_celestial,
                             "Only solutions that record preserved geometry are reused")

    def test_background_copy_matches_known_sky_and_reuses_the_solution_without_a_catalog_lookup(self):
        from services.browser_runner import engine
        from test_guided_astrometry import field

        image, metadata, hints, catalog, points, sky = field(mirrored=True)
        header = fits.Header({**metadata, "RA": hints["center_ra"], "DEC": hints["center_dec"], "DATE-OBS": "2026-10-17"})
        reference = {key: self.context[key] for key in ("reference_file", "revision")}
        request = {**self.context, "jobId": str(self.job)}
        with patch.object(engine, "ROOT", self.root), patch.object(engine, "_reference_image", return_value=(reference, image, header)):
            root = engine.root_for(request["jobId"])
            copied = engine.dispatch({**request, "command": "solve-copy"})
            Path(copied["path"]).rename(root / "reference.fits")
            self.assertEqual(fits.Header.fromstring(copied["header"])["DATE-OBS"], header["DATE-OBS"])
            np.testing.assert_array_equal(fits.getdata(root / "reference.fits"), image)
            with patch("app.comparison_stars.query_gaia", return_value=catalog):
                solved = engine.dispatch({**request, "command":"solve-copy-match", "header":copied["header"]})
            self.assertGreaterEqual(solved["matched_stars"], 25)
            projected = np.column_stack(WCS(fits.Header.fromstring(solved["wcs_header"])).world_to_pixel(sky))
            self.assertLess(np.max(np.linalg.norm(projected - points, axis=1)), .03)
            with patch.object(engine, "chart", side_effect=AssertionError("Review must not block on guide projection")):
                adopted = engine.dispatch({**request, "command":"solve-adopt", "solution":solved, "status_only":True})
                self.assertEqual(adopted["wcs_sha256"], solved["wcs_sha256"])
                self.assertTrue(adopted["reference_status_only"])
            with patch.object(engine, "chart", return_value={}), patch("app.guided_astrometry.solve") as second_match:
                restored = engine.solve_local(root, request)
                second_match.assert_not_called()
                self.assertEqual(restored["wcs_sha256"], solved["wcs_sha256"])

    def test_browser_guided_solve_uses_entered_image_scale(self):
        spec = importlib.util.spec_from_file_location("browser_test_engine_scale", Path(__file__).resolve().parents[2] / "browser_runner" / "engine.py")
        engine = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(engine)
        header = fits.Header({"PIXSCALE": 2.})
        pixels = np.ones((60, 80), dtype=np.float32)
        solved = WCS(naxis=2).to_header()
        with patch.object(engine, "_reference_image", return_value=({"reference_file": "science/frame.fits", "revision": "a" * 64}, pixels, header)), \
                patch.object(engine, "reference_wcs", return_value=(WCS(naxis=2), None)), \
                patch("app.guided_astrometry.solve", return_value=(solved, {})) as guided, \
                patch.object(engine, "adopt_solve", return_value={"state": "succeeded"}):
            result = engine.solve_local(self.root, {"planet_name": "WASP-12 b", "pixel_scale": 1.23})
        self.assertEqual(result["state"], "succeeded")
        hints = guided.call_args.kwargs["hints"]
        self.assertEqual(hints["scale_est"], 1.23)
        self.assertEqual(hints["scale_err"], 25)
        self.assertNotIn("scale_lower", hints)


    def test_deferred_guides_keep_scale_and_project_on_the_verified_solution(self):
        from services.browser_runner import engine
        with fits.open(io.BytesIO(solution_bytes())) as hdul:
            header = hdul[0].header.copy()
        pixels = np.ones((60, 80), dtype=np.float32)
        request = {**self.context, "defer_header_guides": True, "warm_comparisons": True}
        reference = {"reference_file": request["reference_file"], "revision": request["revision"]}
        with patch.object(engine, "_reference_image", return_value=(reference, pixels, header)), \
             patch.object(engine, "chart", return_value={"ra": 15, "dec": 20}) as chart, \
             patch("app.comparison_stars.warm_comparison_field", side_effect=OSError("offline")) as warm:
            preview = engine.solve(self.root, request)
            self.assertEqual((preview["solver"], preview["catalog_state"]), ("header", "pending"))
            self.assertTrue(preview["reference_status_only"])
            chart.assert_not_called()
            warm.assert_not_called()
            manual = engine.solve(self.root, self.context)
            self.assertEqual(manual["pixel_scale"], preview["pixel_scale"])
            self.assertEqual(manual["wcs_sha256"], preview["wcs_sha256"])
            chart.assert_called_once()
            saved = {"solver": "astap", "wcs_sha256": "verified", "state": "succeeded"}
            with patch.object(engine, "reference_wcs", return_value=(WCS(header).celestial, saved)):
                confirmed = engine.solve(self.root, request)
                warm.assert_called_once()
                self.assertEqual(engine.solve(self.root, self.context), confirmed)
                warm.assert_called_once()
            self.assertEqual((confirmed["solver"], confirmed["catalog_state"]), ("astap", "ready"))
            self.assertEqual(chart.call_count, 3)

    def test_header_wcs_does_not_skip_independent_matching_but_saved_solution_is_reused(self):
        from services.browser_runner import engine
        header=fits.Header()
        pixels=np.ones((60,80),dtype=np.float32)
        wcs=WCS(naxis=2)
        wcs.wcs.ctype=['RA---TAN','DEC--TAN']
        request={'planet_name':'WASP-12 b'}
        reference={'reference_file':'frame.fits','revision':'a'*64}
        with patch.object(engine,'_reference_image',return_value=(reference,pixels,header)), \
             patch.object(engine,'reference_wcs',return_value=(wcs,None)), \
             patch('app.guided_astrometry.solve',return_value=(wcs.to_header(),{})) as guided, \
             patch.object(engine,'adopt_solve',return_value={'state':'succeeded','solver':'gaia-pattern'}) as adopt:
            result=engine.solve_local(self.root,request)
            self.assertEqual(result['solver'],'gaia-pattern')
            guided.assert_called_once()
            adopt.assert_called_once()
        with patch.object(engine,'_reference_image',return_value=(reference,pixels,header)), \
             patch.object(engine,'reference_wcs',return_value=(wcs,{'solver':'gaia-pattern'})), \
             patch('app.guided_astrometry.solve') as guided, \
             patch.object(engine,'solve',return_value={'state':'succeeded','solver':'gaia-pattern'}) as cached:
            self.assertEqual(engine.solve_local(self.root,request)['solver'],'gaia-pattern')
            guided.assert_not_called()
            cached.assert_called_once()
