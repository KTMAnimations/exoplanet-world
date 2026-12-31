import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import numpy as np
from astropy.io import fits
from fastapi import HTTPException
from pydantic import ValidationError

from app.models import JobState, ReductionStatus, StartReductionRequest, TargetCheckRequest
from app.store import JobStore


class SelectionStartTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": self.temporary.name})
        self.environment.start()
        from app import main
        self.main = main
        self.store = JobStore()
        self.job = str(uuid4())
        self.root = Path(self.temporary.name) / self.job
        self.root.mkdir()
        self.dataset = self.root / "dataset"
        self.dataset.mkdir()
        self.frames = []
        for name in ("frame.fits", "healthy.fits", "three.fits", "four.fits", "five.fits"):
            fits.writeto(self.dataset / name, np.ones((100, 120)), fits.Header({"FILTER": "V"}))
            self.frames.append({"path": name, "width": 120, "height": 100, "error": None})
        (self.root / "observation-review.json").write_text(json.dumps({"frames": self.frames}))
        self.store.create(ReductionStatus(job_id=self.job, state=JobState.READY, progress=18, message="Ready"))
        self.store_patch = patch.object(main, "store", self.store)
        self.store_patch.start()
        self.selection = {"reference_frame": "frame.fits", "target": [63, 48], "comparisons": [[20, 35]],
                          "planet_name": "CoRoT-2 b", "pixel_binning": "2x2", "filter_name": "MObs CV",
                          "latitude": 31.675467, "longitude": -110.951376, "elevation": 1268}

    def tearDown(self):
        self.main.frame_preparation.cancel(self.root / "dataset")
        self.store_patch.stop()
        self.environment.stop()
        self.temporary.cleanup()

    def test_color_camera_requires_explicit_confirmation_before_queueing(self):
        for frame in self.frames:
            fits.writeto(self.dataset / frame["path"], np.ones((100, 120)), fits.Header({"FILTER": "V", "BAYERPAT": "RGGB"}), overwrite=True)
        request = StartReductionRequest(observer_code="TEST", selection=self.selection)
        with patch.object(self.main.executions, "active", return_value=False), patch.object(self.main.executions, "submit") as submit:
            with self.assertRaises(HTTPException) as error:
                self.main.start_job(self.job, request, None)
            self.assertIn("Confirm green-channel", error.exception.detail)
            submit.assert_not_called()
        self.assertEqual(self.store.get(self.job).state, JobState.READY)

    def test_missing_selection_cannot_reach_worker(self):
        with self.assertRaises(ValidationError):
            StartReductionRequest(observer_code="TEST")

    def test_archive_review_handoff_preserves_session_without_calibration_report(self):
        from app.frame_exclusions import save_exclusions
        review = self.main.observation_review(self.job)
        revision = self.main.review_revision(review)
        save_exclusions(self.root, review, revision, ["three.fits"])
        keys = {"frames", "revision", "settings", "settings_sources", "excluded_frames"}
        with patch.object(self.main, "calibration_review", wraps=self.main.calibration_review) as report:
            for provider in ("eso", "noirlab"):
                source = self.root / f"{provider}-source.json"
                provenance = self.dataset / f"{provider}-provenance.json"
                source.write_text("{}")
                provenance.write_text("{}")
                full = self.main.get_review(self.job, None, prepare=False)
                self.assertIn("calibration_review", full)
                report.reset_mock()
                seed = self.main.get_review(self.job, None, prepare=False, handoff=True)
                self.assertEqual(seed, {key: full[key] for key in keys})
                self.assertEqual(seed["excluded_frames"], ["three.fits"])
                report.assert_not_called()
                with patch.object(self.main.input_retention, "status", return_value={"expired": True}):
                    with self.assertRaises(HTTPException) as error:
                        self.main.get_review(self.job, None, prepare=False, handoff=True)
                    self.assertEqual(error.exception.status_code, 410)
                with patch.object(self.main.frame_preparation, "start", return_value={}), \
                     patch.object(self.main.frame_preparation, "enrich", side_effect=lambda current, _: current):
                    self.assertIn("calibration_review", self.main.get_review(self.job, None, handoff=True))
                report.assert_called_once()
                source.unlink()
                provenance.unlink()
            self.assertIn("calibration_review", self.main.get_review(self.job, None, prepare=False, handoff=True))

    def test_target_advisory_routes_to_shared_runtime_and_busy_only_requests_a_retry(self):
        from app.exotic_reduction import TargetCheckBusy
        request = TargetCheckRequest(reference_file="frame.fits", revision="a" * 64, target=(63, 48))
        expected = {"state": "clear", "blocking": False, "measurement": {"runtime": "wasm"}}
        with patch.object(self.main, "aid_context", return_value=(self.dataset, {})), \
             patch("app.exotic_reduction.reference_target_check", return_value=expected) as portable, \
             patch("app.target_check.check_reference_target") as native:
            self.assertEqual(self.main.target_check(self.job, request, None), expected)
            portable.assert_called_once_with(self.dataset, "frame.fits", (63, 48), "a" * 64)
            native.assert_not_called()
            portable.side_effect = TargetCheckBusy()
            response = self.main.target_check(self.job, request, None)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(json.loads(response.body), {"retry": True})
        self.assertEqual(self.store.get(self.job).state, JobState.READY)

    def test_saturated_reference_does_not_gate_a_mixed_lco_sequence(self):
        mask = np.zeros((100, 120), dtype=np.uint8)
        mask[48, 63] = 2
        header = fits.Header({"ORIGIN": "LCOGT", "RLEVEL": 91, "L1IDBIAS": "bias.fits", "L1IDFLAT": "flat.fits"})
        fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(np.ones((100, 120)), header, name="SCI"),
                      fits.CompImageHDU(mask, name="BPM")]).writeto(self.dataset / "frame.fits", overwrite=True)
        for frame in self.frames[1:]:
            fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(np.ones((100, 120)), header, name="SCI"),
                          fits.CompImageHDU(np.zeros_like(mask), name="BPM")]).writeto(self.dataset / frame["path"], overwrite=True)
        request = StartReductionRequest(observer_code="TEST", selection=self.selection)
        with patch.object(self.main.executions, "active", return_value=False), patch.object(self.main.executions, "submit") as submit, \
             patch.object(self.main, "standard_filters", return_value=["MObs CV"]), \
             patch("app.target_check.check_reference_target", side_effect=RuntimeError("Advisory unavailable")) as advisory:
            response = self.main.start_job(self.job, request, None)
            submit.assert_called_once()
            advisory.assert_not_called()
        self.assertEqual(response.state, JobState.QUEUED)
        self.assertEqual(submit.call_args.args[2].selection, request.selection)

    def test_candidate_without_parameters_stays_ready_and_never_queues(self):
        request = StartReductionRequest(observer_code="TEST", selection={**self.selection, "planet_name": "TOI-999999.01"})
        with patch("app.planet_parameters.resolve_planet_coordinates", return_value={"planet_name": "TOI-999999.01"}), \
                patch.object(self.main.executions, "submit") as submit:
            with self.assertRaises(HTTPException) as error:
                self.main.start_job(self.job, request, None)
            self.assertEqual(error.exception.status_code, 400)
            self.assertIn("Insufficient candidate information", error.exception.detail)
            submit.assert_not_called()
        self.assertEqual(self.store.get(self.job).state, JobState.READY)

    def test_invalid_frame_selection_does_not_queue_exotic(self):
        request = StartReductionRequest(observer_code="TEST", selection={**self.selection, "excluded_frames": ["frame.fits"]})
        with patch.object(self.main.executions, "active", return_value=False), patch.object(self.main.executions, "submit") as submit:
            with self.assertRaises(HTTPException) as error:
                self.main.start_job(self.job, request, None)
            self.assertEqual(error.exception.status_code, 400)
            submit.assert_not_called()
        self.assertEqual(self.store.get(self.job).state, JobState.READY)

    def test_too_few_retained_frames_stay_ready(self):
        request = StartReductionRequest(observer_code="TEST", selection={**self.selection, "excluded_frames": ["five.fits"]})
        with patch.object(self.main.executions, "submit") as submit:
            with self.assertRaises(HTTPException) as error:
                self.main.start_job(self.job, request, None)
            self.assertIn("at least 5 retained science frames", error.exception.detail)
            submit.assert_not_called()
        self.assertEqual(self.store.get(self.job).state, JobState.READY)

    def test_user_selection_reaches_execution_unchanged(self):
        request = StartReductionRequest(observer_code="TEST", selection=self.selection)
        with patch.object(self.main.executions, "active", return_value=False), patch.object(self.main.executions, "submit") as submit, patch.object(self.main, "standard_filters", return_value=["MObs CV"]):
            response = self.main.start_job(self.job, request, None)
        self.assertEqual(response.state, JobState.QUEUED)
        self.assertEqual(submit.call_args.args[2].selection, request.selection)

    def test_incompatible_calibration_is_reported_without_blocking_exotic(self):
        flats = self.dataset / "flats"
        flats.mkdir()
        fits.writeto(flats / "wrong-filter.fits", np.ones((100, 120)), fits.Header({"FILTER": "R"}))
        request = StartReductionRequest(observer_code="TEST", selection=self.selection)
        with patch.object(self.main, "standard_filters", return_value=["MObs CV"]):
            review = self.main.get_review(self.job, None)
        self.assertEqual(review["calibration_review"]["skipped"][0]["file"], "flats/wrong-filter.fits")
        self.assertFalse(review["calibrations"]["flats"])
        with patch.object(self.main.executions, "active", return_value=False), patch.object(self.main.executions, "submit") as submit, patch.object(self.main, "standard_filters", return_value=["MObs CV"]):
            response = self.main.start_job(self.job, request, None)
            self.assertEqual(response.state, JobState.QUEUED)
            submit.assert_called_once()
        self.assertTrue((flats / "wrong-filter.fits").exists())

    def test_compatible_calibration_can_queue_exotic(self):
        flats = self.dataset / "flats"
        flats.mkdir()
        fits.writeto(flats / "matching.fits", np.ones((100, 120)), fits.Header({"FILTER": "V"}))
        request = StartReductionRequest(observer_code="TEST", selection=self.selection)
        with patch.object(self.main.executions, "active", return_value=False), patch.object(self.main.executions, "submit") as submit, patch.object(self.main, "standard_filters", return_value=["MObs CV"]):
            response = self.main.start_job(self.job, request, None)
        self.assertEqual(response.state, JobState.QUEUED)
        submit.assert_called_once()

    def test_unknown_filter_requires_measured_bounds(self):
        request = StartReductionRequest(observer_code="TEST", selection={**self.selection, "filter_name": "CV"})
        with patch.object(self.main.executions, "active", return_value=False), patch.object(self.main.executions, "submit") as submit, patch.object(self.main, "standard_filters", return_value=["MObs CV"]):
            with self.assertRaises(HTTPException) as error:
                self.main.start_job(self.job, request, None)
            self.assertIn("wavelength bounds", error.exception.detail)
            submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
