import json
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.calibration import CalibrationSession, calibrate_reference, prepare_frame, read_image
from app.frame_preparation import FramePreparation
from app.reference_context import review_revision


class FramePreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dataset = Path(self.temp.name) / "dataset"
        self.dataset.mkdir()
        self.manager = FramePreparation()
        self.header = fits.Header({"EXPTIME": 30., "FILTER": "V", "TELESCOP": "Fixture", "INSTRUME": "CCD", "CCD-TEMP": -10.})
        y, x = np.mgrid[:20, :20]
        self.flat = .8 + x / 50
        self.flat /= self.flat.mean()
        self.signals = [background + 200 * np.exp(-((x-10)**2+(y-10)**2)/8) for background in [100, 101, 99, 100, 101, 400]]
        self.frames = []
        for index, signal in enumerate(self.signals):
            name = f"{index}.fits"
            self.write(name, signal * self.flat + 1020)
            self.frames.append({"path": name, "name": name, "width": 20, "height": 20, "error": None, "warning": None})
        self.write("biases/b.fits", np.full((20, 20), 1000.), exposure=0)
        self.write("darks/d.fits", np.full((20, 20), 1020.))
        self.write("flats/f.fits", 15000 * self.flat + 1000 + 20 * 2/30, exposure=2)
        self.review = {"frames": self.frames}
        self.revision = review_revision(self.review)
        (self.dataset.parent / "observation-review.json").write_text(json.dumps(self.review))
        self.originals = {file: file.read_bytes() for file in self.dataset.rglob("*.fits")}

    def write(self, name, pixels, exposure=None, **values):
        path = self.dataset / name
        path.parent.mkdir(parents=True, exist_ok=True)
        header = self.header.copy()
        if exposure is not None: header["EXPTIME"] = exposure
        for key, value in values.items(): header[key] = value
        fits.writeto(path, pixels, header, overwrite=True)

    def tearDown(self):
        self.manager.cancel(self.dataset)
        self.manager.pool.shutdown(wait=True)
        self.temp.cleanup()

    def finish(self, retry=False):
        self.manager.start(self.dataset, self.review, self.revision, retry=retry)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = self.manager.status(self.dataset, self.revision)
            if state["state"] not in {"queued", "preparing"}: return state
            time.sleep(.01)
        self.fail("Preparation did not finish")

    def test_all_frames_use_shared_calibration_and_background_without_modifying_uploads(self):
        saved = self.finish()
        self.assertEqual(saved["state"], "succeeded")
        self.assertEqual(saved["completed"], 6)
        for index, frame in enumerate(self.frames):
            info = saved["frames"][frame["path"]]
            self.assertEqual(info["view"], "calibrated")
            self.assertEqual(info["calibration"]["applied"], ["bias", "dark", "flat"])
            self.assertEqual(info["screening"]["pixel_basis"], "calibrated")
            self.assertEqual(info["screening"]["background_group_count"], 6)
            file, _ = prepare_frame(self.dataset, {"reference_file": frame["path"], "revision": self.revision})
            np.testing.assert_allclose(fits.getdata(file), self.signals[index], atol=1e-10)
        self.assertEqual([name for name, info in saved["frames"].items() if info["screening"]["sequence_warning"]], ["5.fits"])
        for file, original in self.originals.items(): self.assertEqual(file.read_bytes(), original)
        self.assertNotIn("excluded_frames", saved)
        first, _ = prepare_frame(self.dataset, {"reference_file": "0.fits", "revision": self.revision})
        second, _ = prepare_frame(self.dataset, {"reference_file": "1.fits", "revision": self.revision})
        self.assertTrue((first.parent / "master-bias.fits").samefile(second.parent / "master-bias.fits"))

    def test_evicted_cache_is_regenerated_without_changing_originals_or_frame_flags(self):
        import shutil
        saved = self.finish()
        original = {file: file.read_bytes() for file in self.dataset.rglob("*.fits")}
        from app.preview import calibrated_selection_preview
        from app.reference_context import reference_context
        reference = reference_context(self.dataset, "0.fits")
        before = calibrated_selection_preview(self.dataset, reference, prepared=saved["frames"]["0.fits"]["calibration"])
        shutil.rmtree(self.dataset.parent / "preview-calibration")
        self.assertEqual(self.manager.status(self.dataset, self.revision)["state"], "idle")
        after = calibrated_selection_preview(self.dataset, reference, prepared=saved["frames"]["0.fits"]["calibration"])
        self.assertEqual(after["pixels"], before["pixels"])
        restored = self.finish()
        self.assertEqual(restored["state"], "succeeded")
        self.assertEqual(restored["frames"], saved["frames"])
        for file, data in original.items():
            self.assertEqual(file.read_bytes(), data)

    def test_preparation_is_background_and_requests_share_one_task(self):
        entered, release = Event(), Event()
        original = CalibrationSession.prepare
        def blocked(session, reference):
            entered.set(); release.wait(5)
            return original(session, reference)
        try:
            with patch.object(CalibrationSession, "prepare", blocked):
                start = self.manager.start(self.dataset, self.review, self.revision)
                self.assertEqual(start["state"], "queued")
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.manager.start(self.dataset, self.review, self.revision)["state"], "queued")
                self.assertEqual(len(self.manager.tasks), 1)
                release.set()
                saved = self.finish()
                self.assertEqual(saved["state"], "succeeded")
        finally: release.set()

    def test_cached_pixels_are_reused_for_reference_and_reduction_revision(self):
        self.finish()
        reference = {"reference_file": "0.fits", "revision": self.revision}
        with patch.object(CalibrationSession, "calibrate", side_effect=AssertionError("recalibration")):
            selected, selected_report = calibrate_reference(self.dataset, reference)
            staged, staged_report = CalibrationSession(self.dataset).prepare({**reference, "revision": "reduction"})
        self.assertEqual(selected, staged)
        self.assertEqual(selected_report["cache_key"], staged_report["cache_key"])
        np.testing.assert_allclose(read_image(staged)[0], self.signals[0], atol=1e-10)

    def test_outdated_screening_is_recomputed_without_changing_review_or_exclusions(self):
        first = self.finish()
        review_file = self.dataset.parent / "observation-review.json"
        original_review = review_file.read_bytes()
        exclusions = self.dataset.parent / "frame-exclusions.json"
        exclusions.write_text('{"excluded_frames": ["3.fits"]}')
        original_exclusions = exclusions.read_bytes()
        outdated = json.loads(self.manager.path(self.dataset).read_text())
        outdated["screening_version"] -= 1
        outdated["frames"]["0.fits"]["screening"]["sequence_warning"] = "Old background warning"
        self.manager.path(self.dataset).write_text(json.dumps(outdated))
        refreshed = self.finish()
        self.assertEqual(refreshed["state"], "succeeded")
        self.assertEqual(refreshed["screening_version"], first["screening_version"])
        self.assertIsNone(refreshed["frames"]["0.fits"]["screening"]["sequence_warning"])
        self.assertEqual([name for name, info in refreshed["frames"].items() if info["screening"]["sequence_warning"]], ["5.fits"])
        self.assertEqual(review_revision(self.review), self.revision)
        self.assertEqual(review_file.read_bytes(), original_review)
        self.assertEqual(exclusions.read_bytes(), original_exclusions)
        for file, original in self.originals.items(): self.assertEqual(file.read_bytes(), original)

    def test_partial_missing_and_existing_calibration_are_explicit_and_not_mixed(self):
        for file in self.dataset.rglob("*.fits"):
            if any(part in {"darks", "flats"} for part in file.parts): file.unlink()
        self.write("1.fits", self.signals[1], BIASSUB=True)
        saved = self.finish()
        self.assertEqual(saved["frames"]["0.fits"]["calibration"]["applied"], ["bias"])
        self.assertFalse(saved["frames"]["0.fits"]["calibration"]["full_calibration"])
        self.assertEqual(saved["frames"]["1.fits"]["calibration"]["existing_steps"], ["bias"])
        self.assertEqual(saved["frames"]["1.fits"]["screening"]["background_group_count"], 1)
        (self.dataset / "biases/b.fits").unlink()
        saved = self.finish()
        self.assertEqual(saved["frames"]["0.fits"]["view"], "uploaded")
        self.assertEqual(saved["frames"]["0.fits"]["calibration"]["applied"], [])
        self.assertEqual(saved["frames"]["0.fits"]["screening"]["pixel_basis"], "uploaded")
        self.assertEqual(saved["frames"]["1.fits"]["view"], "calibrated")
        np.testing.assert_array_equal(fits.getdata(self.dataset / "1.fits"), self.signals[1])

    def test_failed_calibration_is_visible_and_never_silently_used_in_reduction(self):
        self.write("flats/f.fits", np.full((20, 20), 1.), exposure=2)
        saved = self.finish()
        self.assertEqual(saved["state"], "succeeded")
        self.assertIn("no valid positive", saved["frames"]["0.fits"]["calibration_error"])
        self.assertIn("unavailable", saved["frames"]["0.fits"]["screening"])
        with self.assertRaisesRegex(ValueError, "no valid positive"):
            CalibrationSession(self.dataset).prepare({"reference_file": "0.fits", "revision": "reduction"})

    def test_cancelled_preparation_can_resume_and_cached_science_changes_invalidate(self):
        first = self.finish()
        original_key = first["frames"]["0.fits"]["calibration"]["cache_key"]
        self.write("0.fits", self.signals[0] * self.flat + 1030)
        changed = self.finish()
        self.assertNotEqual(changed["frames"]["0.fits"]["calibration"]["cache_key"], original_key)
        path = self.manager.path(self.dataset)
        interrupted = {**changed, "state": "preparing"}
        path.write_text(json.dumps(interrupted))
        self.assertEqual(self.finish()["state"], "succeeded")


    def test_incremental_browser_preparation_yields_each_frame_and_matches_full_scientific_checks(self):
        from app.frame_preparation import VERSION, SCREENING_VERSION
        payload = {'version': VERSION, 'screening_version': SCREENING_VERSION, 'revision': self.revision,
                   'state': 'queued', 'completed': 0, 'total': len(self.frames), 'frames': {}}
        session = CalibrationSession(self.dataset)
        for count in range(1, len(self.frames) + 1):
            self.manager.run(self.dataset, self.review, session, payload, Event(), max_frames=1)
            payload = json.loads(self.manager.path(self.dataset).read_text())
            self.assertEqual(payload['completed'], count)
            self.assertEqual(len(payload['frames']), count)
            self.assertEqual(payload['state'], 'succeeded' if count == len(self.frames) else 'preparing')
        self.assertNotIn('_measurements', payload)
        full = self.finish()
        self.assertEqual(payload['frames'], full['frames'])
        self.assertEqual({file: file.read_bytes() for file in self.originals}, self.originals)
