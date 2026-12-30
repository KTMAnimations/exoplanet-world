import json
import os
import shutil
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.calibration import CalibrationSession, calibrate_reference, prepare_frame, read_image
from app.frame_preparation import FramePreparation
from app.reference_context import review_revision


class FramePreparationTests(unittest.TestCase):
    def test_exporting_review_for_local_transfer_does_not_start_server_preparation(self):
        from types import SimpleNamespace
        from uuid import uuid4
        from fastapi.testclient import TestClient
        job = str(uuid4()); root = Path(self.temp.name) / job; root.mkdir()
        shutil.move(str(self.dataset), root / 'dataset')
        self.dataset = root / 'dataset'
        with patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': self.temp.name, 'EXOPLANET_WORLD_DATA_ROOT': self.temp.name + '/inputs',
                                    'EXOPLANET_WORLD_WORKER_TOKEN': 'local-review-transfer-test'}):
            from app import main
            with patch.object(main, 'store', SimpleNamespace(path=Path(self.temp.name) / 'jobs.sqlite3')), \
                 patch.object(main, 'observation_review', return_value=self.review), \
                 patch.object(main.frame_preparation, 'start') as start:
                response = TestClient(main.app).get(f'/jobs/{job}/review?prepare=false',
                    headers={'Authorization': 'Bearer local-review-transfer-test'})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(response.json()['frames']), len(self.frames))
                start.assert_not_called()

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

    def test_frame_navigation_checks_its_cache_and_full_status_still_detects_other_evictions(self):
        saved = self.finish()
        key = saved['frames']['1.fits']['calibration']['cache_key']
        (self.dataset.parent / 'preview-calibration' / key / 'reference.fits').unlink()
        with patch.object(self.manager, 'frame_cached', wraps=self.manager.frame_cached) as checked:
            selected = self.manager.status(self.dataset, self.revision, reference_file='0.fits')
        self.assertEqual(selected['state'], 'succeeded')
        self.assertEqual(checked.call_count, 1)
        self.assertEqual(selected['frames']['0.fits'], saved['frames']['0.fits'])
        self.assertEqual(self.manager.status(self.dataset, self.revision, reference_file='1.fits')['state'], 'idle')
        self.assertEqual(self.manager.status(self.dataset, self.revision)['state'], 'idle')
        self.assertEqual(self.manager.status(self.dataset, 'stale', reference_file='0.fits')['state'], 'idle')

    def test_preparation_is_background_and_requests_share_one_task(self):
        entered, release = Event(), Event()
        original = CalibrationSession.prepare
        def blocked(session, reference, **options):
            entered.set(); release.wait(5)
            return original(session, reference, **options)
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

    def test_unchanged_checkpoint_is_parsed_once_and_original_changes_invalidate_it(self):
        from app import frame_preparation
        saved = self.finish()
        frame_preparation._read_preparation.cache_clear()
        with patch.object(frame_preparation.json, "loads", wraps=json.loads) as parse:
            self.assertEqual(self.manager.status(self.dataset, self.revision), saved)
            self.assertEqual(self.manager.status(self.dataset, self.revision), saved)
            self.assertEqual(parse.call_count, 1)
            path = self.manager.path(self.dataset)
            stamp = path.stat()
            replacement = {**saved, "message": "Changed checkpoint"}
            path.write_text(json.dumps(replacement))
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(self.manager.status(self.dataset, self.revision)["message"], "Changed checkpoint")
            self.assertEqual(parse.call_count, 2)
        #parsed metadata never hides deleted caches
        shutil.rmtree(self.dataset.parent / "preview-calibration")
        self.assertEqual(self.manager.status(self.dataset, self.revision)["state"], "idle")

    def test_malformed_disposable_checkpoint_can_be_rebuilt(self):
        for value in ([], None, {}, {"state": [], "frames": {}}, {"state": "succeeded", "frames": []},
                      {"state": "succeeded", "frames": {"0.fits": None}}):
            with self.subTest(value=value):
                self.manager.path(self.dataset).write_text(json.dumps(value))
                self.assertEqual(self.manager.status(self.dataset, self.revision)["state"], "idle")
        self.assertEqual(self.finish()["state"], "succeeded")

    def test_cached_pixels_are_reused_for_reference_and_reduction_revision(self):
        self.finish()
        reference = {"reference_file": "0.fits", "revision": self.revision}
        with patch.object(CalibrationSession, "calibrate", side_effect=AssertionError("recalibration")):
            selected, selected_report = calibrate_reference(self.dataset, reference)
            staged, staged_report = CalibrationSession(self.dataset).prepare({**reference, "revision": "reduction"})
        self.assertEqual(selected, staged)
        self.assertEqual(selected_report["cache_key"], staged_report["cache_key"])
        np.testing.assert_allclose(read_image(staged)[0], self.signals[0], atol=1e-10)

    def test_native_preparation_reuses_pixels_and_reserves_only_missing_masters(self):
        session = CalibrationSession(self.dataset)
        with patch("app.calibration.require_space") as reserve, \
                patch("app.frame_preparation.frame_warning", side_effect=AssertionError("reread image")), \
                patch("app.frame_preparation.measure_background", side_effect=AssertionError("reread background")):
            first = self.manager.measure(self.frames[0], session, self.revision)
            second = self.manager.measure(self.frames[1], session, self.revision)
            self.assertEqual(self.manager.measure(self.frames[0], session, self.revision), first)
        self.assertEqual(first[0]["view"], "calibrated")
        self.assertEqual(second[0]["view"], "calibrated")
        self.assertEqual([call.args[1] for call in reserve.call_args_list],
                         [4 * self.signals[0].nbytes, self.signals[1].nbytes])
        self.assertEqual(len(session._master_digests), 3)
        session.release_images()
        self.assertFalse(session._master_digests)

    def test_preview_sessions_reuse_classification_but_recheck_changed_originals(self):
        from app import calibration
        with patch.object(calibration, "_frame_kind", wraps=calibration._frame_kind) as classify:
            first = CalibrationSession(self.dataset)
            count = classify.call_count
            self.assertEqual(count, len(self.frames))
            self.assertEqual(CalibrationSession(self.dataset).files, first.files)
            self.assertEqual(classify.call_count, count)
            source = self.dataset / "0.fits"
            stamp = source.stat()
            self.write("0.fits", self.signals[0], IMAGETYP="Dark Frame")
            os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertIn(source, CalibrationSession(self.dataset).files)
            self.assertEqual(classify.call_count, count + 1)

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

    def test_original_dtype_warning_and_previews_match_after_reusing_decoded_pixels(self):
        for directory in ("biases", "darks", "flats"):
            shutil.rmtree(self.dataset / directory)
        for index, dtype in enumerate((np.uint16, np.float32, np.float64)):
            with self.subTest(dtype=dtype):
                frame = self.frames[index]
                self.write(frame["path"], self.signals[index].astype(dtype))
                session = CalibrationSession(self.dataset)
                original, cached = {}, {}
                with patch("app.frame_preparation.frame_warning", side_effect=AssertionError("warning reread")), \
                        patch("app.frame_preparation.read_image", side_effect=AssertionError("preview reread")), \
                        patch("app.frame_preparation.measure_background", side_effect=AssertionError("background reread")):
                    first = self.manager.measure(frame, session, self.revision, overview=original)
                second = self.manager.measure(frame, session, self.revision, overview=cached)
                self.assertIn("background_adu", first[1])
                self.assertIn("pixels", original)
                self.assertEqual(first, second)
                self.assertEqual(original, cached)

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

    def pause_after_two_frames(self):
        write = self.manager.write
        def checkpoint(path, payload):
            write(path, payload)
            if payload['state'] == 'preparing' and payload['completed'] == 2:
                self.manager.cancelled[path].set()
        with patch.object(self.manager, 'write', side_effect=checkpoint):
            self.manager.start(self.dataset, self.review, self.revision)
            future = self.manager.tasks[self.manager.path(self.dataset)]
            future.result(timeout=10)
        self.assertEqual(json.loads(self.manager.path(self.dataset).read_text())['completed'], 2)

    def test_restart_resumes_completed_measurements_and_keeps_internal_checkpoints_private(self):
        expected = self.finish()['frames']
        self.manager.path(self.dataset).unlink()
        self.pause_after_two_frames()
        self.manager.pool.shutdown(wait=True)
        self.manager = FramePreparation()
        public = self.manager.status(self.dataset, self.revision)
        self.assertTrue(public['interrupted'])
        self.assertNotIn('_measurements', public)
        with patch.object(CalibrationSession, 'prepare', autospec=True, side_effect=CalibrationSession.prepare) as prepare:
            queued = self.manager.start(self.dataset, self.review, self.revision)
            self.assertEqual(queued['completed'], 2)
            self.assertNotIn('_measurements', queued)
            finished = self.finish()
        self.assertEqual([call.args[1]['reference_file'] for call in prepare.call_args_list], ['2.fits', '3.fits', '4.fits', '5.fits'])
        self.assertEqual(finished['frames'], expected)
        for file, original in self.originals.items(): self.assertEqual(file.read_bytes(), original)

    def test_changed_source_with_restored_mtime_cannot_resume_old_measurements(self):
        self.pause_after_two_frames()
        source = self.dataset / '0.fits'
        stamp = source.stat()
        self.write('0.fits', self.signals[0] * self.flat + 1030)
        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with patch.object(CalibrationSession, 'prepare', autospec=True, side_effect=CalibrationSession.prepare) as prepare:
            queued = self.manager.start(self.dataset, self.review, self.revision)
            self.assertEqual(queued['completed'], 0)
            self.assertEqual(self.finish()['state'], 'succeeded')
        self.assertEqual(prepare.call_count, 6)

    def test_executor_shutdown_preserves_the_last_batch_for_the_next_worker(self):
        entered, release = Event(), Event()
        write = self.manager.write
        def checkpoint(path, payload):
            write(path, payload)
            if payload['state'] == 'preparing' and payload['completed'] == 2:
                entered.set()
                self.assertTrue(release.wait(5))
        try:
            with patch('app.frame_preparation.BATCH_FRAMES', 2), \
                 patch.object(self.manager, 'write', side_effect=checkpoint), \
                 self.assertLogs('app.frame_preparation', level='WARNING'):
                self.manager.start(self.dataset, self.review, self.revision)
                self.assertTrue(entered.wait(5))
                future = self.manager.tasks[self.manager.path(self.dataset)]
                self.manager.pool.shutdown(wait=False)
                release.set()
                future.result(timeout=5)
            self.assertEqual(self.manager.tasks, {})
            saved = self.manager.status(self.dataset, self.revision)
            self.assertEqual(saved['completed'], 2)
            self.assertTrue(saved['interrupted'])
            self.assertEqual(saved['message'], 'Frame preparation paused. Retry to resume completed checks.')
            self.manager = FramePreparation()
            with patch.object(CalibrationSession, 'prepare', autospec=True, side_effect=CalibrationSession.prepare) as prepare:
                self.assertEqual(self.finish()['state'], 'succeeded')
            self.assertEqual(prepare.call_count, 4)
        finally:
            release.set()

    def test_changed_measurement_identity_and_evicted_calibration_cannot_skip_work(self):
        self.pause_after_two_frames()
        with patch.object(self.manager, 'identity', return_value='changed algorithm'), \
             patch.object(CalibrationSession, 'prepare', autospec=True, side_effect=CalibrationSession.prepare) as prepare:
            self.assertEqual(self.finish()['state'], 'succeeded')
        self.assertEqual(prepare.call_count, 6)
        self.manager.path(self.dataset).unlink()
        self.pause_after_two_frames()
        saved = json.loads(self.manager.path(self.dataset).read_text())
        key = saved['frames']['0.fits']['calibration']['cache_key']
        shutil.rmtree(self.dataset.parent / 'preview-calibration' / key)
        with patch.object(CalibrationSession, 'prepare', autospec=True, side_effect=CalibrationSession.prepare) as prepare:
            self.assertEqual(self.finish()['state'], 'succeeded')
        self.assertEqual([call.args[1]['reference_file'] for call in prepare.call_args_list], ['0.fits', '2.fits', '3.fits', '4.fits', '5.fits'])

    def test_observations_take_short_turns_instead_of_waiting_for_a_whole_sequence(self):
        other = self.dataset.parent / 'other' / 'dataset'
        shutil.copytree(self.dataset, other)
        (other.parent / 'observation-review.json').write_text(json.dumps(self.review))
        entered, release = Event(), Event()
        prepare = CalibrationSession.prepare
        order = []
        previous_session = None
        def tracked(session, reference, **options):
            nonlocal previous_session
            if previous_session is not None and previous_session is not session:
                self.assertEqual(previous_session.read.cache_info().currsize, 0)
            previous_session = session
            order.append(session.dataset)
            if len(order) == 1:
                entered.set()
                self.assertTrue(release.wait(5))
            return prepare(session, reference, **options)
        try:
            with patch('app.frame_preparation.BATCH_FRAMES', 2), \
                 patch.object(CalibrationSession, 'prepare', tracked), \
                 patch.object(self.manager, 'identity', wraps=self.manager.identity) as identity:
                self.manager.start(self.dataset, self.review, self.revision)
                self.assertTrue(entered.wait(5))
                self.manager.start(other, self.review, self.revision)
                release.set()
                self.assertEqual(self.finish()['state'], 'succeeded')
                deadline = time.monotonic() + 10
                while self.manager.status(other, self.revision)['state'] in ('queued', 'preparing') and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertEqual(self.manager.status(other, self.revision)['state'], 'succeeded')
                self.assertEqual(identity.call_count, 2)
            self.assertEqual(order, [self.dataset, self.dataset, other, other] * 3)
        finally:
            release.set()
            self.manager.cancel(other)

    def test_cancelling_a_queued_observation_never_recreates_its_deleted_inputs(self):
        other = self.dataset.parent / 'other' / 'dataset'
        shutil.copytree(self.dataset, other)
        entered, release = Event(), Event()
        prepare = CalibrationSession.prepare
        def blocked(session, reference, **options):
            entered.set()
            self.assertTrue(release.wait(5))
            return prepare(session, reference, **options)
        try:
            with patch.object(CalibrationSession, 'prepare', blocked):
                self.manager.start(self.dataset, self.review, self.revision)
                self.assertTrue(entered.wait(5))
                self.manager.start(other, self.review, self.revision)
                self.manager.cancel(other)
                shutil.rmtree(other.parent)
                release.set()
                self.assertEqual(self.finish()['state'], 'succeeded')
            self.assertFalse(other.parent.exists())
        finally:
            release.set()

    def test_active_cancellation_waits_for_the_writer_and_does_not_schedule_another_turn(self):
        entered, release = Event(), Event()
        prepare = CalibrationSession.prepare
        def blocked(session, reference, **options):
            entered.set()
            self.assertTrue(release.wait(5))
            return prepare(session, reference, **options)
        try:
            with patch.object(CalibrationSession, 'prepare', blocked), ThreadPoolExecutor(max_workers=1) as calls:
                self.manager.start(self.dataset, self.review, self.revision)
                self.assertTrue(entered.wait(5))
                path = self.manager.path(self.dataset)
                stopped = self.manager.cancelled[path]
                cancelled = calls.submit(self.manager.cancel, self.dataset)
                self.assertTrue(stopped.wait(5))
                release.set()
                cancelled.result(timeout=5)
            self.assertEqual(self.manager.tasks, {})
            shutil.rmtree(self.dataset.parent)
            self.manager.pool.shutdown(wait=True)
            self.assertFalse(self.dataset.parent.exists())
        finally:
            release.set()


class LcoAstrometryWarningTests(unittest.TestCase):
    def frame(self, directory, **cards):
        from astropy.io import fits
        header = fits.Header({"ORIGIN": "LCOGT", "RLEVEL": 91, **cards})
        path = Path(directory) / "frame.fits.fz"
        fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(np.zeros((8, 8), dtype=np.float32), header, name="SCI")]).writeto(path)
        return path

    def test_a_failed_banzai_solution_is_flagged_and_a_good_one_is_not(self):
        from app.frame_preparation import ASTROMETRY_FAILED, lco_astrometry_warning
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(lco_astrometry_warning(self.frame(directory, WCSERR=4)), ASTROMETRY_FAILED)
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(lco_astrometry_warning(self.frame(directory, WCSERR=0)))
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(lco_astrometry_warning(self.frame(directory, WCSERR=4, ORIGIN="Other")))
