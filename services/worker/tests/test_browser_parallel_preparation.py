import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from app.browser_frame_preparation import Preparation, cached_preview
from app.reference_context import review_revision
from services.browser_runner import engine
from services.worker.tests import test_browser_frame_preview as fixtures


class BrowserParallelPreparationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.expected = self.root / "expected"
        self.owner = self.root / "owner"
        self.remote = self.root / "remote"
        fixtures.BrowserFramePreviewTests.preparation_dataset(self.expected, 6)
        fixtures.BrowserFramePreviewTests.preparation_dataset(self.owner, 6)
        self.review = json.loads((self.owner / "observation-review.json").read_text())
        self.revision = review_revision(self.review)
        self.context = Preparation(self.owner, self.revision)
        (self.remote / "dataset").mkdir(parents=True)
        (self.remote / "observation-review.json").write_text(json.dumps(self.review))
        for file in self.context.session.files:
            destination = self.remote / "dataset" / file.relative_to(self.context.dataset)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, destination)
        self.remote_context = Preparation(self.remote, self.revision)
        self.remote_context.token = self.context.token

    def tearDown(self):
        self.temporary.cleanup()

    def remote_frame(self, index, playback=True):
        name = self.review["frames"][index]["path"]
        source = self.owner / "dataset" / name
        destination = self.remote / "dataset" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        self.context.source_hashes[index] = self.context.session.digest(source)
        result = self.remote_context.measure(index, playback=playback)
        self.context.validate_result(result)
        for path in result["artifacts"]:
            destination = self.owner / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.remote / path, destination)
        return result

    def test_out_of_order_workers_preserve_checks_calibration_and_preview_pixels(self):
        expected = engine.prepare_frames(self.expected)
        self.assertEqual(self.context.plan()["identity"], self.remote_context.plan()["identity"])
        originals = {path: path.read_bytes() for path in self.owner.rglob("*.fits")}
        for index in [3, 0, 5, 1, 4, 2]:
            result = self.remote_frame(index) if index % 2 else self.context.measure(index)
            self.assertIn("preview", result)
            actual = self.context.commit(result)
        self.assertEqual(actual["state"], "succeeded")
        self.assertEqual(actual["frames"], expected["frames"])
        for index in range(6):
            preview = cached_preview(self.owner, index, self.revision)
            expected_preview = engine.frame(self.expected, {"index": index, "revision": self.revision, "resolution": "preview"}, calibrated=True)
            self.assertEqual(preview, expected_preview)
        for path, data in originals.items():
            self.assertEqual(path.read_bytes(), data)

    def test_preparation_writes_the_overview_once_and_full_detail_reuses_its_statistics(self):
        from app import browser_frame_preparation, image_preview_cache, preview as pixel_preview
        with patch.object(pixel_preview, "save_preview", wraps=image_preview_cache.save_preview) as generic, \
                patch.object(browser_frame_preparation, "save_preview", wraps=image_preview_cache.save_preview) as commit:
            self.context.commit(self.context.measure(0))
            preview = cached_preview(self.owner, 0, self.revision)
            self.assertEqual(sum(isinstance(call.args[1], dict) and "pixels" in call.args[1]
                                 for mock in (generic, commit) for call in mock.call_args_list), 1)
            with patch("app.preview._image_statistics", side_effect=AssertionError("repeated full image analysis")):
                full = engine.frame(self.owner, {"index": 0, "revision": self.revision}, calibrated=True)
            self.assertEqual(full["histogram"], preview["histogram"])
            self.assertEqual(full["auto_limits"], preview["auto_limits"])

    def test_checks_without_playback_images_match_and_the_image_is_made_when_first_viewed(self):
        expected = engine.prepare_frames(self.expected)
        shown = Preparation(self.expected, self.revision)
        with patch("app.preview._pixel_preview", side_effect=AssertionError("playback image made during the checks")):
            for index in [3, 0, 5, 1, 4, 2]:
                result = self.remote_frame(index, playback=False) if index % 2 else self.context.measure(index, playback=False)
                self.assertNotIn("preview", result)
                actual = self.context.commit(result)
        self.assertEqual(actual["state"], "succeeded")
        self.assertEqual(actual["frames"], expected["frames"])
        self.assertFalse((self.owner / "previews").exists())
        for index in range(6):
            with_image = shown.measure(index)
            self.assertIn("preview", with_image)
            checked = actual["frames"][self.review["frames"][index]["path"]]
            self.assertEqual(with_image["info"], {key: value for key, value in checked.items() if key != "screening"})
            self.assertIsNone(cached_preview(self.owner, index, self.revision))
            request = {"index": index, "revision": self.revision, "resolution": "preview"}
            self.assertEqual(engine.frame(self.owner, request, calibrated=True), engine.frame(self.expected, request, calibrated=True))

    def test_unchanged_pixels_are_checked_the_same_without_playback_images(self):
        #no calibration frames reads raw pixels
        plain = self.root / "plain"
        fixtures.BrowserFramePreviewTests.preparation_dataset(plain, 6)
        shutil.rmtree(plain / "dataset" / "darks")
        with_images, without = Preparation(plain, self.revision), Preparation(plain, self.revision)
        for index in range(6):
            shown = with_images.measure(index)
            with patch("app.preview._pixel_preview", side_effect=AssertionError("playback image made during the checks")):
                hidden = without.measure(index, playback=False)
            self.assertEqual(shown["info"]["calibration"]["applied"], [])
            self.assertIn("preview", shown)
            self.assertNotIn("preview", hidden)
            for key in ("info", "measurement", "artifacts"):
                self.assertEqual(hidden[key], shown[key])

    def test_a_request_without_playback_reaches_the_frame_check(self):
        from app import browser_frame_preparation
        request = {"jobId": "job", "command": "preparation-local", "revision": self.revision, "token": self.context.token}
        with patch.object(engine, "root_for", return_value=self.owner), \
                patch.dict(browser_frame_preparation.contexts, {str(self.owner): self.context}), \
                patch.object(self.context, "measure", wraps=self.context.measure) as measure:
            engine.dispatch({**request, "index": 0, "playback": False})
            measure.assert_called_with(0, playback=False)
            engine.dispatch({**request, "index": 1})
            measure.assert_called_with(1, playback=True)
        self.assertIsNone(cached_preview(self.owner, 0, self.revision))
        self.assertIsNotNone(cached_preview(self.owner, 1, self.revision))

    def test_partial_checkpoint_resumes_without_repeating_completed_frames(self):
        #masters combine before first frame finishes
        self.assertTrue(self.context.session.files)
        self.assertEqual(self.context.plan()["status"]["message"], "Combining calibration frames…")
        self.context.commit(self.remote_frame(4))
        resumed = Preparation(self.owner, self.revision)
        self.assertEqual(resumed.plan()["status"]["message"], "Preparing frames 1 / 6…")
        self.assertEqual(resumed.plan()["remaining"], [0, 1, 2, 3, 5])
        for index in resumed.plan()["remaining"]:
            actual = resumed.commit(resumed.measure(index))
        self.assertEqual(actual["frames"], engine.prepare_frames(self.expected)["frames"])
        self.assertEqual(Preparation(self.owner, self.revision).plan()["remaining"], [])

    def test_large_sequence_checkpoints_are_complete_and_atomically_recoverable(self):
        from app.frame_preparation import FramePreparation
        root = self.root / "large"
        fixtures.BrowserFramePreviewTests.preparation_dataset(root, 65)
        revision = review_revision(json.loads((root / "observation-review.json").read_text()))
        context = Preparation(root, revision)
        path = root / "frame-preparation.json"
        for index in (5, 21, 2):
            result = context.measure(index, playback=False)
            result["info"]["warning"] = 'Test "message" \n Ω'
            status = context.commit(result, incremental=True)
            self.assertEqual(list(status["frames"]), [f"science/{index:03}.fits"])
            self.assertTrue(status["incremental"])
            self.assertEqual(json.loads(path.read_text()), context.payload)
        before = path.read_bytes()
        interrupted = context.measure(12, playback=False)
        with patch.object(Path, "replace", side_effect=OSError("disk failure")), self.assertRaisesRegex(OSError, "disk failure"):
            context.commit(interrupted, incremental=True)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(context.payload, json.loads(before))
        self.assertEqual(context.commit(interrupted)["completed"], 4)
        self.assertEqual(json.loads(path.read_text()), context.payload)
        FramePreparation.write(path, context.payload)
        resumed = Preparation(root, revision)
        self.assertEqual(resumed.plan()["remaining"], [index for index in range(65) if index not in (5, 21, 2, 12)])
        resumed.commit(resumed.measure(0, playback=False))
        self.assertEqual(json.loads(path.read_text()), resumed.payload)

    def test_partial_disk_snapshots_resume_replaced_old_and_incompatible_files(self):
        from app.browser_frame_preparation import _DiskCheckpoint
        from app.frame_preparation import FramePreparation
        from zipfile import ZipFile
        root = self.root / "checkpoint"
        fixtures.BrowserFramePreviewTests.preparation_dataset(root, 65)
        revision = review_revision(json.loads((root / "observation-review.json").read_text()))
        path = root / "frame-preparation.json"
        updates = []

        def atomic(name, inode, append):
            self.assertEqual(Path(name), path.resolve())
            self.assertEqual(inode, path.stat().st_ino)
            self.assertTrue(append())
            updates.append(inode)
            return True

        def commit(index, warning=None):
            context.commit({"token": context.token, "revision": revision, "index": index,
                            "info": {"view": "uploaded", "warning": warning},
                            "measurement": {"unavailable": "fixture"}}, incremental=True)
            self.assertEqual(json.loads(path.read_text()), context.payload)

        context = Preparation(root, revision)
        commit(10)
        #legacy checkpoint starts a fresh layout
        context = Preparation(root, revision)
        context.disk_checkpoint = _DiskCheckpoint(atomic)
        commit(2)
        self.assertEqual(updates, [])
        commit(30, 'Quoted "message" \n Ω')
        self.assertEqual(len(updates), 1)
        snapshot = self.root / "partial.zip"
        engine.snapshot(root, snapshot)
        with ZipFile(snapshot) as archive:
            self.assertEqual(archive.read(path.name), path.read_bytes())
        FramePreparation.write(path, context.payload)
        commit(1)
        self.assertEqual(len(updates), 1)
        commit(4, "x" * 150000)
        self.assertEqual(len(updates), 1)
        #busy readers keep their original snapshot
        with path.open("rb") as old, patch.object(context.disk_checkpoint, "atomic", return_value=False) as refused:
            before = path.read_bytes()
            commit(20)
            refused.assert_called_once()
            self.assertEqual(old.read(), before)
        resumed = Preparation(root, revision)
        self.assertEqual(resumed.plan()["remaining"], [i for i in range(65) if i not in (10, 2, 30, 1, 4, 20)])
        for index in resumed.plan()["remaining"]:
            commit(index)
        self.assertEqual(context.payload["state"], "succeeded")
        self.assertEqual(path.read_bytes(), json.dumps(context.payload, allow_nan=False, separators=(",", ":")).encode())
        FramePreparation.write(path, {**context.payload, "version": -1, "state": "preparing"})
        context = Preparation(root, revision)
        self.assertEqual(context.plan()["remaining"], list(range(65)))
        context.disk_checkpoint = _DiskCheckpoint(atomic)
        commit(4)
        self.assertEqual(context.payload["completed"], 1)

    def test_disk_checkpoints_require_a_supported_browser_and_long_sequence(self):
        from app.browser_frame_preparation import _disk_checkpoint
        from types import SimpleNamespace
        fs = SimpleNamespace()
        with patch("sys.platform", "emscripten"), patch.dict("sys.modules", {"pyodide_js": SimpleNamespace(FS=fs)}):
            self.assertIsNone(_disk_checkpoint(512))
            fs.updateFrameCheckpoint = lambda *args: False
            self.assertIsNone(_disk_checkpoint(255))
            disk = _disk_checkpoint(256)
            control = json.dumps({"state": "preparing", "message": "x" * 1024}).encode()
            self.assertFalse(disk.write(self.root / "unused", control, {"frames": b"", "_measurements": b""}, {}))
        self.assertIsNone(_disk_checkpoint(512))

    def test_short_disk_write_retries_from_last_committed_snapshot(self):
        from app.browser_frame_preparation import _DiskCheckpoint
        from contextlib import contextmanager
        from types import SimpleNamespace
        root = self.root / "short"
        fixtures.BrowserFramePreviewTests.preparation_dataset(root, 65)
        revision = review_revision(json.loads((root / "observation-review.json").read_text()))
        path = root / "frame-preparation.json"
        context = Preparation(root, revision)
        original = Path.open

        @contextmanager
        def short_write():
            with original(path, "r+b", buffering=0) as stream:
                yield SimpleNamespace(seek=stream.seek, write=lambda chunk: stream.write(chunk[:-1]))

        def atomic(name, inode, append):
            before = path.read_bytes()
            try:
                with patch.object(Path, "open", return_value=short_write()):
                    return append()
            except OSError:
                path.write_bytes(before)
                raise

        context.disk_checkpoint = _DiskCheckpoint(atomic)
        context.commit(context.measure(7, playback=False))
        before = path.read_bytes()
        request = context.measure(9, playback=False)
        with self.assertRaisesRegex(OSError, "save the frame checks"):
            context.commit(request)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(context.payload, json.loads(before))
        self.assertEqual(context.commit(request)["completed"], 2)
        self.assertEqual(json.loads(path.read_text()), context.payload)

    def test_incremental_progress_is_opt_in_and_final_screening_is_complete(self):
        from app import browser_frame_preparation
        request = {"jobId": "job", "revision": self.revision, "token": self.context.token, "playback": False}
        with patch.object(engine, "root_for", return_value=self.owner), \
                patch.dict(browser_frame_preparation.contexts, {str(self.owner): self.context}):
            for index in (0, 3, 1, 2, 5, 4):
                if index == 3:
                    status = engine.dispatch({**request, "command": "preparation-commit", "incremental": True,
                                              **self.remote_frame(index, playback=False)})
                else:
                    status = engine.dispatch({**request, "command": "preparation-local", "index": index,
                                              "incremental": index != 1})
                if index not in (1, 4):
                    self.assertTrue(status["incremental"])
                    self.assertEqual(list(status["frames"]), [f"science/{index:03}.fits"])
                else:
                    self.assertNotIn("incremental", status)
                    self.assertEqual(len(status["frames"]), status["completed"])
            self.assertEqual(status["state"], "succeeded")
            self.assertTrue(all("screening" in info for info in status["frames"].values()))

    def test_stale_or_wrong_frame_results_cannot_modify_a_checkpoint(self):
        result = self.remote_frame(1)
        for patch in [{"token": "old-run"}, {"revision": "old-review"}, {"index": -1},
                      {"artifacts": ["../../original.fits"]},
                      {"preview": {**result["preview"], "file": "science/999.fits"}},
                      {"info": {**result["info"], "calibration": {**result["info"]["calibration"], "source_sha256": "wrong"}}}]:
            with self.assertRaises(ValueError):
                self.context.commit({**result, **patch})
        self.assertEqual(self.context.payload["completed"], 0)

    def test_browser_banzai_checks_share_one_open_file_only_during_measurement(self):
        from astropy.io import fits
        from types import SimpleNamespace
        from app.browser_frame_preparation import archive_cache, read_archive_preview, warm_archive_frame
        from services.worker.tests.test_lco import raw_frame, image_data, frame_record, query

        frame = frame_record(raw_frame(), query("HAT-P-32 b"))
        source = self.root / frame["filename"]
        source.write_bytes(image_data(frame))
        path = "science/" + source.name
        opened = []
        read = fits.open

        def track(*args, **kwargs):
            opened.append(read(*args, **kwargs))
            return opened[-1]

        def measure(runtime):
            sha = hashlib.sha256(source.read_bytes()).hexdigest()
            self.assertTrue(warm_archive_frame(self.root, runtime, path, sha, source, playback=False))
            self.assertTrue(all(hdus._file.closed for hdus in opened))
            return read_archive_preview(archive_cache(self.root, runtime) / (source.name + ".gz"), playback=False)

        with patch.object(fits, "open", side_effect=track):
            expected = measure("1" * 64)
            self.assertEqual(len(opened), 3)
            with patch("app.calibration.sys", SimpleNamespace(platform="emscripten")):
                self.assertEqual(measure("2" * 64), expected)
                self.assertEqual(len(opened), 4)
                source.write_bytes(image_data(frame, bad=False))
                changed = measure("3" * 64)
                self.assertEqual(len(opened), 5)
                self.assertEqual(changed["info"]["calibration"]["masked_bad_pixels"], 0)
                self.assertEqual(expected["info"]["calibration"]["masked_bad_pixels"], 1)
                source.write_bytes(image_data(frame, OBSTYPE="BIAS"))
                digest = hashlib.sha256(source.read_bytes()).hexdigest()
                self.assertFalse(warm_archive_frame(self.root, "4" * 64, path, digest, source, playback=False))
                self.assertTrue(opened[-1]._file.closed)

    def test_browser_banzai_retry_preserves_warnings_and_invalid_calibrations(self):
        from astropy.io import fits
        from types import SimpleNamespace
        import warnings
        from app.calibration import CalibrationSession
        from services.worker.tests.test_lco import raw_frame, image_data, frame_record, query

        frame = frame_record(raw_frame(), query("HAT-P-32 b"))
        dataset = self.root / "dataset"
        (dataset / "science").mkdir(parents=True)
        (dataset / "lco-provenance.json").write_text("{}")
        (self.root / "lco-source.json").write_text("{}")
        path = "science/" + frame["filename"]
        source = dataset / path
        source.write_bytes(image_data(frame))
        read = fits.open

        def noisy(*args, **kwargs):
            warnings.warn("unusual FITS metadata", RuntimeWarning)
            return read(*args, **kwargs)

        reference = {"reference_file": path, "revision": "test"}
        with patch("app.calibration.sys", SimpleNamespace(platform="emscripten")):
            with warnings.catch_warnings(record=True) as messages, patch.object(fits, "open", side_effect=noisy):
                warnings.simplefilter("always")
                CalibrationSession(dataset).prepare(reference, decoded=[])
            self.assertEqual([str(msg.message) for msg in messages], ["unusual FITS metadata"] * 2)
            source.write_bytes(image_data(frame, L1IDFLAT="UNKNOWN"))
            with self.assertRaisesRegex(ValueError, "missing its BANZAI calibration provenance"):
                CalibrationSession(dataset).prepare(reference, decoded=[])

    def test_download_preparation_binds_bytes_runtime_path_and_final_review(self):
        from app.browser_frame_preparation import archive_cache, warm_archive_frame
        from app.file_integrity import browser_verified
        from app.lco_inputs import inflate_liverpool
        from types import SimpleNamespace
        from services.worker.tests.test_lco import raw_frame, image_data, frame_record, query
        from services.worker.tests.test_liverpool import HEADER
        from astropy.io import fits
        import numpy as np

        for provider in ("lco", "liverpool"):
            root = self.root / provider
            root.mkdir()
            if provider == "lco":
                frame = frame_record(raw_frame(), query("HAT-P-32 b"))
                name = frame["filename"]
                original = self.root / name
                original.write_bytes(image_data(frame))
            else:
                name = "h_e_20190125_44_286_1_1.fits.gz"
                original = self.root / name
                header = fits.Header({k: v for k, v in HEADER.items() if not k.startswith("NAXIS")})
                fits.writeto(original, np.ones((HEADER["NAXIS2"], HEADER["NAXIS1"]), dtype=np.int16), header)
            path, runtime = "science/" + name, "a" * 64
            checksum = hashlib.sha256(original.read_bytes()).hexdigest()
            self.assertTrue(warm_archive_frame(root, runtime, path, checksum, original))
            hidden = "c" * 64
            with patch("app.preview._pixel_preview", side_effect=AssertionError("Unused playback")), \
                    patch("app.inspector.sys", SimpleNamespace(platform="emscripten")), \
                    patch.dict(browser_verified, {str(original.resolve()): (original.stat().st_size, checksum)}), \
                    patch("app.lco_inputs.inflate_liverpool", wraps=inflate_liverpool) as inflated:
                self.assertTrue(warm_archive_frame(root, hidden, path, checksum, original, playback=False))
                self.assertEqual(inflated.call_count, int(provider == "liverpool"))
            self.assertFalse((root / "dataset").exists())
            self.assertFalse((root / "frame-preparation.json").exists())
            dataset = root / "dataset"
            (dataset / "science").mkdir(parents=True)
            shutil.copyfile(original, dataset / path)
            (root / f"{provider}-source.json").write_text("{}")
            (dataset / f"{provider}-provenance.json").write_text("{}")
            width, height = (14, 12) if provider == "lco" else (HEADER["NAXIS1"], HEADER["NAXIS2"])
            review = {"frames": [{"path": path, "width": width, "height": height, "warning": "from completed inspection"}]}
            (root / "observation-review.json").write_text(json.dumps(review))
            revision = review_revision(review)
            cold = Preparation(root, revision, "b" * 64)
            self.assertEqual(cold.plan()["download_prepared"], [])
            expected = cold.measure(0)
            context = Preparation(root, revision, runtime)
            automatic = Preparation(root, revision, hidden)
            checks_only = {k: v for k, v in expected.items() if k != "preview"}
            with patch("app.frame_preparation.FramePreparation.measure", side_effect=AssertionError("Repeated pixel checks")):
                self.assertEqual(context.plan()["download_prepared"], [0])
                got = context.measure(0)
                self.assertTrue(warm_archive_frame(root, hidden, path, checksum, original, playback=False))
                for reading in (automatic, context):
                    result = reading.measure(0, playback=False)
                    self.assertNotIn("preview", result)
                    self.assertEqual({**result, "token": expected["token"]}, checks_only)
            self.assertEqual({**got, "token": expected["token"]}, expected)
            #manual sessions can still request playback
            manual = automatic.measure(0)
            self.assertEqual({**manual, "token": expected["token"]}, expected)
            checks = archive_cache(root, hidden) / f"{name}.gz"
            checks.write_bytes(checks.read_bytes()[:-8])
            self.assertEqual(automatic.measure(0, playback=False), checks_only | {"token": automatic.token})
            #different source takes the ordinary path
            (dataset / path).write_bytes(b"changed")
            fresh = Preparation(root, revision, runtime)
            with patch("app.frame_preparation.FramePreparation.measure", return_value=({"calibration_error":"changed"}, {})) as measured:
                self.assertEqual(fresh.measure(0)["info"]["calibration_error"], "changed")
                measured.assert_called_once()

    def test_duplicate_result_does_not_repeat_screening_or_advance_progress(self):
        result = self.remote_frame(1)
        self.context.commit(result)
        actual = self.context.commit(result)
        self.assertEqual(actual["completed"], 1)

    def test_unavailable_calibration_keeps_uploaded_preview_pixels(self):
        for root in (self.owner, self.expected):
            shutil.rmtree(root / "dataset" / "darks")
        context = Preparation(self.owner, self.revision)
        for index in range(6):
            context.commit(context.measure(index))
            self.assertEqual(cached_preview(self.owner, index, self.revision),
                             engine.frame(self.expected, {"index": index, "revision": self.revision,
                                                        "resolution": "preview"}, calibrated=True))
        self.assertEqual(context.payload["frames"], engine.prepare_frames(self.expected)["frames"])


if __name__ == "__main__":
    unittest.main()
