"""API regression tests use temporary FITS fixtures, never public observations."""
import base64
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import numpy as np
from astropy.io import fits
from fastapi.testclient import TestClient

from app.models import JobState, ReductionStatus
from app.reference_context import review_revision
from app.store import JobStore


class ReferenceApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"EXORELAY_WORK_ROOT": self.temporary.name, "EXORELAY_WORKER_TOKEN": "fixture-token"})
        self.environment.start()
        from app import main
        self.main = main
        self.store = JobStore()
        self.job = str(uuid4())
        self.root = Path(self.temporary.name) / self.job
        self.dataset = self.root / "dataset"
        self.dataset.mkdir(parents=True)
        self.frames = [{"path": name, "width": 2, "height": 2, "error": None} for name in ["earlier.fits", "later.fits"]]
        for index, frame in enumerate(self.frames):
            fits.writeto(self.dataset / frame["path"], np.array([[1.25, 3], [-4, 9.5]]) + index)
        self.review = {"frames": self.frames, "settings": {}, "telescope": "Fixture", "calibrations": {}}
        (self.root / "observation-review.json").write_text(json.dumps(self.review))
        self.revision = review_revision(self.review)
        self.store.create(ReductionStatus(job_id=self.job, state=JobState.READY, progress=18, message="Ready"))
        self.store_patch = patch.object(main, "store", self.store)
        self.store_patch.start()
        self.client = TestClient(main.app)
        self.headers = {"Authorization": "Bearer fixture-token"}
        self.body = {"reference_file": "later.fits", "revision": self.revision, "calibrated": False, "planet_name": "WASP-12 b"}

    def tearDown(self):
        self.main.frame_preparation.cancel(self.dataset)
        self.client.close()
        self.store_patch.stop()
        self.environment.stop()
        self.temporary.cleanup()

    def test_exclusions_save_restore_and_validate_without_starting(self):
        url = f"/jobs/{self.job}/review"
        body = {"revision": self.revision, "excluded_frames": ["earlier.fits"]}
        self.assertEqual(self.client.patch(url, json=body).status_code, 401)
        response = self.client.patch(url, headers=self.headers, json=body)
        self.assertEqual(response.status_code, 200)
        with patch.object(self.main, "standard_filters", return_value=[]):
            self.assertEqual(self.client.get(url, headers=self.headers).json()["excluded_frames"], ["earlier.fits"])
        for paths in [["unknown.fits"], ["earlier.fits", "later.fits"]]:
            self.assertEqual(self.client.patch(url, headers=self.headers, json={**body, "excluded_frames": paths}).status_code, 422)
        self.assertEqual(self.client.patch(url, headers=self.headers, json={**body, "revision": "a" * 64}).status_code, 409)
        self.assertEqual(self.store.get(self.job).state, JobState.READY)
        self.assertFalse((self.root / "inits.json").exists())
        self.assertEqual(self.client.patch(url, headers=self.headers, json={**body, "excluded_frames": []}).json()["excluded_frames"], [])

    def test_new_scientific_endpoints_require_authentication(self):
        for path in ["report", "transit-model?planet_name=WASP-12%20b"]:
            self.assertEqual(self.client.get(f"/jobs/{self.job}/{path}").status_code, 401)
        for path in ["diagnostics", "diagnostics/status", "refit", "selection/catalog", "observing-setup", "refit-filter"]:
            self.assertEqual(self.client.post(f"/jobs/{self.job}/{path}", json={}).status_code, 401)

    def test_frame_request_reuses_its_review_and_retains_reference_validation(self):
        from app.reference_context import reference_context
        snapshot = {**self.review, "color_review_version": 1}
        (self.root / "observation-review.json").write_text(json.dumps(snapshot))
        expected = reference_context(self.dataset, "later.fits", self.revision)
        with patch("app.reference_context._read_review", side_effect=AssertionError("Review was read twice")):
            self.assertEqual(reference_context(self.dataset, "later.fits", self.revision, review=snapshot), expected)
            response = self.client.get(f"/jobs/{self.job}/frames/1", headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["frame_review_revision"], self.revision)
            for name in ("../later.fits", "/later.fits", "missing.fits"):
                with self.assertRaises(ValueError):
                    reference_context(self.dataset, name, review=snapshot)
            with self.assertRaisesRegex(ValueError, "changed"):
                reference_context(self.dataset, "later.fits", "stale", review=snapshot)
            (self.dataset / "later.fits").unlink()
            with self.assertRaisesRegex(ValueError, "unavailable"):
                reference_context(self.dataset, "later.fits", review=snapshot)

    def test_filter_refit_requires_a_completed_result_and_current_report_revision(self):
        url = f"/jobs/{self.job}/refit-filter"
        self.assertEqual(self.client.get(url, headers=self.headers, params={"observer_code": "TEST"}).status_code, 409)
        self.store.update(self.job, state=JobState.SUCCEEDED)
        review = {"required": True, "revision": "a" * 64, "bounds": [586., 592.2]}
        with patch("app.filter_refit.review_filter_refit", return_value=review), patch.object(self.main.executions, "submit") as submit:
            self.assertEqual(self.client.get(url, headers=self.headers, params={"observer_code": "TEST"}).json(), review)
            self.assertEqual(self.client.post(url, headers=self.headers, json={"observer_code": "TEST", "revision": "b" * 64}).status_code, 409)
            submit.assert_not_called()
            response = self.client.post(url, headers=self.headers, json={"observer_code": "TEST", "revision": "a" * 64})
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()["state"], "queued")
            self.assertEqual(submit.call_args.args[2].refit, {"revision": "a" * 64})
            self.assertEqual(self.client.post(url, headers=self.headers, json={"observer_code": "TEST", "revision": "a" * 64}).status_code, 409)
            self.assertEqual(submit.call_count, 1)

    def test_submission_setup_backfills_a_completed_job_without_reducing_or_resetting_it(self):
        url = f"/jobs/{self.job}/observing-setup"
        self.assertEqual(self.client.post(url, headers=self.headers).status_code, 409)
        self.store.update(self.job, state=JobState.SUCCEEDED)
        with patch("app.observing_setup.refresh_lco_setup", return_value={"instrument": "lco", "telescope": "LCO OGG 2m0a"}) as refresh:
            response = self.client.post(url, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        refresh.assert_called_once_with(self.root.resolve())
        self.assertEqual(self.store.get(self.job).state, JobState.SUCCEEDED)
        self.assertFalse((self.root / "inits.json").exists())

    def test_status_restores_refit_field_images_only_after_completion_without_reducing(self):
        url = f"/jobs/{self.job}"
        with patch("app.filter_refit.restore_filter_refit_field", return_value=True) as restore, patch.object(self.main.executions, "submit") as submit:
            self.client.get(url, headers=self.headers)
            restore.assert_not_called()
            self.store.update(self.job, state=JobState.RUNNING, message="Refitting saved light curve")
            self.client.get(url, headers=self.headers)
            restore.assert_not_called()
            self.store.update(self.job, state=JobState.SUCCEEDED, progress=100, message="Filter refit complete")
            response = self.client.get(url, headers=self.headers)
            self.assertEqual(response.json()["state"], "succeeded")
            self.assertEqual(response.json()["progress"], 100)
            restore.assert_called_once_with(self.root.resolve())
            submit.assert_not_called()

    def test_saved_transit_result_can_load_without_any_external_catalog_request(self):
        self.store.update(self.job, state=JobState.SUCCEEDED)
        result = {"planetName": "TrES-3 b", "parameters": {"radiusRatio": {"value": .18}}}
        with patch.object(self.main, "saved_result", return_value=result), patch.object(self.main, "nasa_parameters") as nasa:
            response = self.client.get(f"/jobs/{self.job}/transit-model", params={"planet_name": "TRES-3 b", "catalog": "false"}, headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["result"], result)
            nasa.assert_not_called()

    def test_nasa_failure_preserves_a_saved_fit_and_ready_jobs_do_not_reuse_old_results(self):
        self.store.update(self.job, state=JobState.SUCCEEDED)
        result = {"planetName": "TrES-3 b", "parameters": {"radiusRatio": {"value": .18}}}
        with patch.object(self.main, "saved_result", return_value=result) as saved, patch.object(self.main, "nasa_parameters", return_value=(None, "NASA unavailable")):
            response = self.client.get(f"/jobs/{self.job}/transit-model", params={"planet_name": "TRES-3 b"}, headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["result"], result)
            self.assertEqual(response.json()["nasaError"], "NASA unavailable")
            self.store.update(self.job, state=JobState.READY); saved.reset_mock()
            response = self.client.get(f"/jobs/{self.job}/transit-model", params={"planet_name": "TRES-3 b"}, headers=self.headers)
            self.assertIsNone(response.json()["result"])
            saved.assert_not_called()

    def test_diagnostic_status_restores_without_starting_and_rejects_stale_reference(self):
        body = {"reference_file": "later.fits", "revision": self.revision, "target": [0,0], "comparisons": [[1,1]], "excluded_frames": ["earlier.fits"]}
        with patch.object(self.main.diagnostics, "status", return_value={"state": "succeeded"}) as status, patch.object(self.main.diagnostics, "start") as start:
            response = self.client.post(f"/jobs/{self.job}/diagnostics/status", json=body, headers=self.headers)
            self.assertEqual(response.json()["state"], "succeeded")
            self.assertEqual(status.call_args.args[1].excluded_frames, ["earlier.fits"])
            start.assert_not_called()
            status.reset_mock()
            response = self.client.post(f"/jobs/{self.job}/diagnostics/status", json={**body, "revision": "b"*64}, headers=self.headers)
            self.assertEqual(response.status_code, 409)
            status.assert_not_called()

    def test_catalog_retry_is_separate_from_solving_and_validates_reference(self):
        body = {"reference_file": "later.fits", "revision": self.revision, "planet_name": "WASP-12 b", "calibrated": False}
        with patch.object(self.main.plate_solver, "retry_catalog", return_value={"state": "succeeded", "catalog_state": "pending"}) as lookup, patch.object(self.main.plate_solver, "start") as solve:
            response = self.client.post(f"/jobs/{self.job}/selection/catalog", json=body, headers=self.headers)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(lookup.call_args.kwargs["planet_name"], "WASP-12 b")
            solve.assert_not_called()
            lookup.reset_mock()
            response = self.client.post(f"/jobs/{self.job}/selection/catalog", json={**body, "revision": "b"*64}, headers=self.headers)
            self.assertEqual(response.status_code, 409)
            lookup.assert_not_called()

    def test_authentication_covers_review_pixels_and_image_aids(self):
        for path in ["review", "frames/0", "selection/solve"]:
            self.assertEqual(self.client.get(f"/jobs/{self.job}/{path}").status_code, 401)
        self.assertEqual(self.client.post(f"/jobs/{self.job}/selection/calibrate", json=self.body).status_code, 401)
        self.assertEqual(self.client.post(f"/jobs/{self.job}/selection/suggestions", json={**self.body,
            "target": [0, 0], "filter_name": "V"}).status_code, 401)

    def test_suggestion_api_checks_reference_target_and_solver_validation(self):
        body = {**self.body, "target": [0, 0], "filter_name": "V", "method": "hybrid"}
        with patch.object(self.main.comparison_suggester, "start", return_value={"state": "queued"}) as suggest:
            response = self.client.post(f"/jobs/{self.job}/selection/suggestions", headers=self.headers, json=body)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(suggest.call_args.args[1]["reference_file"], "later.fits")
            self.assertEqual(suggest.call_args.args[2].target, (0, 0))
            suggest.reset_mock()
            response = self.client.post(f"/jobs/{self.job}/selection/suggestions", headers=self.headers, json={**body, "reference_file": "../foreign.fits"})
            self.assertEqual(response.status_code, 409)
            suggest.assert_not_called()
        response = self.client.post(f"/jobs/{self.job}/selection/solve", headers=self.headers, json={**self.body, "solver": "unknown"})
        self.assertEqual(response.status_code, 422)
        with patch.object(self.main.plate_solver, "start", return_value={"state": "queued"}) as start:
            for choice in ("auto", "local-astrometry.net"):
                response = self.client.post(f"/jobs/{self.job}/selection/solve", headers=self.headers, json={**self.body, "solver": choice})
                self.assertEqual(response.status_code, 202)
                self.assertEqual(start.call_args.kwargs["solver"], choice)
            response = self.client.post(f"/jobs/{self.job}/selection/solve", headers=self.headers, json=self.body)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(start.call_args.kwargs["solver"], "auto")

    def test_suggestions_status_reconstructs_same_cache_request(self):
        url = f"/jobs/{self.job}/selection/suggestions"
        params = {"reference_file": "later.fits", "revision": self.revision, "planet_name": "WASP-12 b",
            "target_x": "0", "target_y": "1", "filter_name": "Johnson V", "method": "gaia", "calibrated": "false"}
        with patch.object(self.main.comparison_suggester, "status", return_value={"state": "idle"}) as status:
            response = self.client.get(url, headers=self.headers, params=params)
            self.assertEqual(response.status_code, 200)
            request = status.call_args.args[2]
            self.assertEqual(request.target, (0, 1))
            self.assertEqual(request.method, "gaia")
            self.assertEqual(request.filter_name, "Johnson V")
            self.assertFalse(request.calibrated)
        self.assertEqual(self.client.get(url, headers=self.headers, params={**params, "target_x": "-1"}).status_code, 422)

    def test_default_pixel_preview_preserves_values_and_originals(self):
        original = (self.dataset / "later.fits").read_bytes()
        pixels = self.client.get(f"/jobs/{self.job}/frames/1", headers=self.headers)
        self.assertEqual(pixels.status_code, 200)
        self.assertEqual(pixels.headers["content-type"], "application/json")
        payload = pixels.json()
        self.assertEqual(payload['pixels']['dtype'], 'float64-le', 'Existing open tabs retain their supported encoding')
        self.assertNotIn("image", payload)
        decoded = np.frombuffer(base64.b64decode(payload["pixels"]["data"]), dtype="<f8").reshape(2, 2)
        np.testing.assert_array_equal(decoded, fits.getdata(self.dataset / "later.fits"))
        self.assertEqual(payload["frame_review_revision"], self.revision)
        self.assertEqual((self.dataset / "later.fits").read_bytes(), original)

    def test_full_detail_encoding_is_opt_in_and_reconstructs_exact_original_values(self):
        url = f'/jobs/{self.job}/frames/1'
        legacy = self.client.get(url, headers=self.headers).json()
        compact = self.client.get(url + '?pixel_encoding=lossless', headers=self.headers).json()
        self.assertEqual(compact['pixels']['dtype'], 'float32-le')
        expected = np.frombuffer(base64.b64decode(legacy['pixels']['data']), dtype='<f8')
        actual = np.frombuffer(base64.b64decode(compact['pixels']['data']), dtype='<f4').astype('<f8')
        self.assertEqual(actual.tobytes(), expected.tobytes())
        self.assertEqual({k:v for k,v in compact.items() if k != 'pixels'}, {k:v for k,v in legacy.items() if k != 'pixels'})
        self.assertEqual(self.client.get(url + '?pixel_encoding=unknown', headers=self.headers).status_code, 422)

    def test_compact_preview_reduces_transfer_preserves_statistics_and_never_changes_source_pixels(self):
        data = np.arange(2048 * 1536, dtype=np.float64).reshape(1536, 2048) / 7 - 200
        file = self.dataset / "later.fits"
        fits.writeto(file, data, overwrite=True)
        original = file.read_bytes()
        url = f"/jobs/{self.job}/frames/1"
        self.assertEqual(self.client.get(url + "?resolution=preview").status_code, 401)
        self.assertEqual(self.client.get(url + "?resolution=unknown", headers=self.headers).status_code, 422)
        full = self.client.get(url, headers=self.headers).json()
        response = self.client.get(url + "?resolution=preview", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        compact = response.json()
        self.assertEqual((compact["source_width"], compact["source_height"]), (2048, 1536))
        self.assertEqual((compact["width"], compact["height"], compact["sample_stride"]), (512, 384, 4))
        decoded = np.frombuffer(base64.b64decode(compact["pixels"]["data"]), dtype="<f4").reshape(384, 512)
        np.testing.assert_allclose(decoded, data.reshape(384, 4, 512, 4).mean(axis=(1, 3)))
        self.assertEqual(compact["sample_method"], "mean")
        self.assertEqual(len(full["pixels"]["data"]), len(compact["pixels"]["data"]) * 32)
        for key in ["minimum", "maximum", "histogram", "auto_limits", "mean", "warning", "calibration", "frame_review_revision"]:
            self.assertEqual(compact[key], full[key])
        self.assertNotIn("resolution", full)
        self.assertEqual(file.read_bytes(), original)

    def test_existing_ready_job_gets_all_frame_flags_without_reuploading_or_changing_reference(self):
        fits.writeto(self.dataset / "later.fits", np.ones((2, 2)), overwrite=True)
        review_file = self.root / "observation-review.json"
        originals = {file: file.read_bytes() for file in [review_file, *self.dataset.iterdir()]}
        with patch.object(self.main, "standard_filters", return_value=["Johnson V"]):
            response = self.client.get(f"/jobs/{self.job}/review", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIsNone(payload["frames"][0]["warning"])
        self.assertIn("same value", payload["frames"][1]["warning"])
        self.assertEqual(payload["revision"], self.revision)
        self.assertEqual(self.store.get(self.job).state, JobState.READY)
        self.assertFalse((self.root / "inits.json").exists())
        for file, before in originals.items():
            self.assertEqual(file.read_bytes(), before)

    def test_calibration_uses_selected_reference_without_saving_exclusions_or_starting_exotic(self):
        with patch.object(self.main, "calibrated_selection_preview", return_value={"display_only": True}) as prepare:
            response = self.client.post(f"/jobs/{self.job}/selection/calibrate", headers=self.headers, json=self.body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(prepare.call_args.args[1]["reference_file"], "later.fits")
        self.assertEqual(json.loads((self.root / "observation-review.json").read_text()), self.review)
        self.assertEqual(self.store.get(self.job).state, JobState.READY)
        self.assertFalse((self.root / "inits.json").exists())

    def test_review_shows_new_single_pixel_warning_on_an_existing_upload_without_excluding_it(self):
        data = np.random.default_rng(42).normal(450, 1.5, (100, 120))
        for y in (15, 35, 55, 75):
            for x in (15, 35, 55, 75, 95):
                data[y, x] += 500
        fits.writeto(self.dataset / "earlier.fits", data, overwrite=True)
        self.frames[0].update(width=120, height=100)
        for frame in self.frames:
            frame["warning"] = None  # Old inspection passed its basic checks.
        review_file = self.root / "observation-review.json"
        review_file.write_text(json.dumps(self.review))
        revision = review_revision(self.review)
        originals = {file: file.read_bytes() for file in [review_file, *self.dataset.iterdir()]}
        with patch.object(self.main, "standard_filters", return_value=[]):
            response = self.client.get(f"/jobs/{self.job}/review", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("Single-pixel detections dominate", payload["frames"][0]["warning"])
        self.assertIn("star field unverified", payload["frames"][0]["warning"])
        self.assertEqual(payload["excluded_frames"], [])
        self.assertEqual(payload["revision"], revision)
        self.assertEqual(self.store.get(self.job).state, JobState.READY)
        self.assertFalse((self.root / "inits.json").exists())
        for file, before in originals.items():
            self.assertEqual(file.read_bytes(), before)

    def test_frame_review_prepares_pixels_and_keeps_uploaded_preview_available(self):
        biases = self.dataset / "biases"
        biases.mkdir()
        fits.writeto(biases / "b.fits", np.ones((2, 2)), fits.Header({"EXPTIME": 0.}))
        original = (self.dataset / "earlier.fits").read_bytes()
        with patch.object(self.main, "standard_filters", return_value=[]):
            response = self.client.get(f"/jobs/{self.job}/review", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = self.client.get(f"/jobs/{self.job}/review/preparation?revision={self.revision}", headers=self.headers).json()
            if status["state"] == "succeeded": break
            time.sleep(.01)
        self.assertEqual(status["state"], "succeeded")
        self.assertNotIn("calibration_error", status["frames"]["earlier.fits"])
        self.assertIn("unavailable", status["frames"]["earlier.fits"]["screening"])
        with patch("app.calibration.CalibrationSession._digest", side_effect=AssertionError("Playback must not hash calibration files again")):
            response = self.client.get(f"/jobs/{self.job}/frames/0?view=calibrated", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        pixels = np.frombuffer(base64.b64decode(payload["pixels"]["data"]), dtype="<f8").reshape(2, 2)
        np.testing.assert_array_equal(pixels, fits.getdata(self.dataset / "earlier.fits") - 1)
        self.assertEqual(payload["calibration"]["applied"], ["bias"])
        self.assertEqual(payload["preview_view"], "calibrated")
        compact = self.client.get(f"/jobs/{self.job}/frames/0?view=calibrated&resolution=preview", headers=self.headers).json()
        self.assertEqual(compact["resolution"], "preview")
        self.assertEqual(compact["calibration"], payload["calibration"])
        self.assertEqual(compact["preview_view"], "calibrated")
        np.testing.assert_array_equal(np.frombuffer(base64.b64decode(compact["pixels"]["data"]), dtype="<f4").reshape(2, 2), pixels)
        uploaded = self.client.get(f"/jobs/{self.job}/frames/0?view=uploaded", headers=self.headers).json()
        uploaded_pixels = np.frombuffer(base64.b64decode(uploaded["pixels"]["data"]), dtype="<f8").reshape(2, 2)
        np.testing.assert_array_equal(uploaded_pixels, fits.getdata(self.dataset / "earlier.fits"))
        self.assertEqual((self.dataset / "earlier.fits").read_bytes(), original)
        self.assertFalse((self.root / "inits.json").exists())
        self.assertEqual(self.store.get(self.job).state, JobState.READY)
        cached_report = self.root / "preview-calibration" / payload["calibration"]["cache_key"] / "report.json"
        changed = json.loads(cached_report.read_text())
        changed["source_sha256"] = "changed"
        cached_report.write_text(json.dumps(changed))
        self.assertEqual(self.client.get(f"/jobs/{self.job}/frames/0?view=calibrated", headers=self.headers).status_code, 422)

    def test_frame_preparation_rejects_stale_revision_and_unknown_pixel_view(self):
        url = f"/jobs/{self.job}/review/preparation?revision=" + "f" * 64
        self.assertEqual(self.client.get(url, headers=self.headers).status_code, 409)
        self.assertEqual(self.client.post(url, headers=self.headers).status_code, 409)
        self.assertEqual(self.client.get(f"/jobs/{self.job}/frames/0?view=unknown", headers=self.headers).status_code, 422)
        self.assertEqual(self.client.get(f"/jobs/{self.job}/frames/0?view=calibrated", headers=self.headers).status_code, 409)

    def test_stale_revision_or_foreign_file_never_reaches_image_processor(self):
        for changes in [{"revision": "f" * 64}, {"reference_file": "../foreign.fits"}]:
            with patch.object(self.main, "calibrated_selection_preview") as prepare:
                response = self.client.post(f"/jobs/{self.job}/selection/calibrate", headers=self.headers, json={**self.body, **changes})
            self.assertEqual(response.status_code, 409)
            prepare.assert_not_called()

    def test_active_exotic_run_rejects_optional_image_actions(self):
        self.store.update(self.job, state=JobState.RUNNING, progress=20)
        with patch.object(self.main.plate_solver, "start") as solve:
            response = self.client.post(f"/jobs/{self.job}/selection/solve", headers=self.headers, json=self.body)
        self.assertEqual(response.status_code, 409)
        solve.assert_not_called()

    def test_plate_solve_poll_is_bound_to_reference_revision_and_chosen_planet(self):
        with patch.object(self.main.plate_solver, "status", return_value={"state": "idle"}) as status:
            response = self.client.get(f"/jobs/{self.job}/selection/solve", headers=self.headers, params=self.body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(status.call_args.args[1]["reference_file"], "later.fits")
        self.assertEqual(status.call_args.args[1]["revision"], self.revision)
        self.assertEqual(status.call_args.kwargs["planet_name"], "WASP-12 b")

    def test_chosen_planet_reaches_solver_without_header_fallback(self):
        with patch.object(self.main.plate_solver, "start", return_value={"state": "queued"}) as solve:
            response = self.client.post(f"/jobs/{self.job}/selection/solve", headers=self.headers,
                                       json={**self.body, "planet_name": "  WASP-12 b  "})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(solve.call_args.kwargs["planet_name"], "WASP-12 b")

    def test_missing_or_incomplete_planet_never_starts_a_solve(self):
        missing = {key: value for key, value in self.body.items() if key != "planet_name"}
        for body in [missing, {**self.body, "planet_name": "WASP-12"}, {**self.body, "planet_name": " "}]:
            with patch.object(self.main.plate_solver, "start") as solve:
                response = self.client.post(f"/jobs/{self.job}/selection/solve", headers=self.headers, json=body)
            self.assertEqual(response.status_code, 422)
            solve.assert_not_called()

    def test_removing_upload_cancels_its_solver_before_removing_temporary_files(self):
        for name in ["plate-solve-frame1.json", "plate-solve-frame2.json", "plate-solve-frame1.fits", "plate-solve-frame2.fits", "frame-exclusions.json"]:
            (self.root / name).write_bytes(b"saved")
        (self.root / "previews").mkdir()
        (self.root / "previews" / "0.png").write_bytes(b"preview")
        (self.root / "observation-review.json").unlink()
        with patch.object(self.main.plate_solver, "cancel_all") as cancel:
            response = self.client.delete(f"/jobs/{self.job}", headers=self.headers)
        self.assertEqual(response.status_code, 204)
        cancel.assert_called_once_with(self.dataset.resolve())
        self.assertFalse(self.root.exists())
