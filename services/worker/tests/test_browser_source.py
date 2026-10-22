import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from app.browser_source import BROWSER_EXPANDED_LIMIT, browser_source


class BrowserSourceTests(unittest.TestCase):
    def test_export_above_256_mib_keeps_original_bytes_and_does_not_impose_a_browser_cutoff(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); data = root / "data"; data.mkdir()
            original = data / "input.txt"
            with original.open("wb") as stream:
                stream.truncate(257 * 1024**2)
            source, checksum, scratch = browser_source(root, data)
            self.assertEqual(source, original)
            self.assertEqual(source.stat().st_size, 257 * 1024**2)
            self.assertEqual(len(checksum), 64)
            self.assertIsNone(scratch)

    def test_original_upload_and_microobservatory_zip_keep_identical_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); data = root / "data"; data.mkdir()
            for name in ("input.zip", "input.txt", "microobservatory.zip", "lco.zip"):
                destination = (data if name.startswith("input") else root) / name
                destination.write_bytes(b"original-source-bytes")
                source, checksum, scratch = browser_source(root, data)
                self.assertEqual(source, destination)
                self.assertEqual(checksum, hashlib.sha256(destination.read_bytes()).hexdigest())
                self.assertIsNone(scratch)
                destination.unlink()

    def test_lco_export_contains_original_fits_and_provenance_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); dataset = root / "dataset"; (dataset / "science").mkdir(parents=True)
            pixels = b"exact-original-compressed-FITS"
            (dataset / "science/frame.fits.fz").write_bytes(pixels)
            (dataset / "lco-provenance.json").write_text('{"files":[]}')
            (dataset / ".env").write_text("not-observation-data")
            (root / "exotic.log").write_text("not-an-input")
            source, checksum, scratch = browser_source(root, root / "data")
            try:
                self.assertEqual(checksum, hashlib.sha256(source.read_bytes()).hexdigest())
                with zipfile.ZipFile(source) as archive:
                    self.assertEqual(set(archive.namelist()), {"science/frame.fits.fz", "lco-provenance.json"})
                    self.assertEqual(archive.read("science/frame.fits.fz"), pixels)
            finally:
                scratch.cleanup()
            self.assertFalse(source.exists())
            self.assertEqual((dataset / "science/frame.fits.fz").read_bytes(), pixels)

    def test_external_links_fail_without_changing_originals(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); dataset = root / "dataset"; dataset.mkdir()
            original = dataset / "frame.fits"; original.write_bytes(b"large-input-bytes")
            self.assertEqual(original.read_bytes(), b"large-input-bytes")
            outside = root / "private.fits"; outside.write_bytes(b"private")
            try:
                (dataset / "link.fits").symlink_to(outside)
            except OSError:
                self.skipTest("Symlinks unavailable")
            with self.assertRaises(ValueError):
                browser_source(root, root / "data")
            self.assertFalse(list(root.glob("browser-source-*")))

    def test_oversized_sequence_fails_before_packaging_or_reserving_disk_space(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); dataset = root / "dataset"; dataset.mkdir()
            original = dataset / "frame.fits.fz"
            with original.open("wb") as stream:
                stream.truncate(BROWSER_EXPANDED_LIMIT + 1)
            with patch("app.browser_source.require_space") as reserve, self.assertRaisesRegex(OverflowError, "browser's 768 MiB limit"):
                browser_source(root, root / "data")
            reserve.assert_not_called()
            self.assertFalse(list(root.glob("browser-source-*")))
            self.assertEqual(original.stat().st_size, BROWSER_EXPANDED_LIMIT + 1)

    def test_source_route_requires_authentication_and_a_ready_observation(self):
        from fastapi.testclient import TestClient
        from app.models import ReductionStatus, JobState
        from app.store import JobStore
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": temporary + "/work", "EXORELAY_DATA_ROOT": temporary + "/data", "EXORELAY_WORKER_TOKEN": "source-test-token"}):
            from app import main
            store = JobStore(); job_id = str(uuid4())
            store.create(ReductionStatus(job_id=job_id, state=JobState.READY, progress=18, message="Ready"))
            data = Path(temporary) / "data" / job_id; data.mkdir(parents=True)
            (data / "input.txt").write_bytes(b"original")
            with patch.object(main, "store", store):
                client = TestClient(main.app)
                path = f"/jobs/{job_id}/browser-source"
                self.assertEqual(client.get(path).status_code, 401)
                headers = {"Authorization": "Bearer source-test-token"}
                response = client.get(path, headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, b"original")
                self.assertEqual(response.headers["x-browser-source-sha256"], hashlib.sha256(b"original").hexdigest())
                preparation = {store.path.parent / job_id / "frame-preparation.json": object()}
                with patch.object(main.frame_preparation, "tasks", preparation):
                    response = client.get(path, headers=headers)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.content, b"original")
                    self.assertEqual(main.frame_preparation.tasks, preparation)
                with patch.dict(main.diagnostics.tasks, {store.path.parent / job_id / "diagnostics.json": None}):
                    self.assertEqual(client.get(path, headers=headers).status_code, 409)
                store.update(job_id, state=JobState.RUNNING)
                self.assertEqual(client.get(path, headers=headers).status_code, 409)

    def test_failed_archive_export_reports_the_import_failure_without_requesting_a_missing_upload(self):
        from fastapi.testclient import TestClient
        from app.models import ReductionStatus, JobState
        from app.store import JobStore
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": temporary + "/work", "EXORELAY_DATA_ROOT": temporary + "/data", "EXORELAY_WORKER_TOKEN": "source-test-token"}):
            from app import main
            store = JobStore(); job_id = str(uuid4())
            error = "This complete sequence needs about 29.3 GB free for import, review and reduction; 29.1 GB is available."
            store.create(ReductionStatus(job_id=job_id, state=JobState.FAILED, progress=3, message="Inspection failed"))
            store.update(job_id, error=error)
            root = store.path.parent / job_id; root.mkdir()
            with patch.object(main, "store", store):
                client = TestClient(main.app)
                for manifest in ("lco-source.json", "microobservatory-source.json"):
                    with self.subTest(manifest=manifest):
                        saved = root / manifest; saved.write_text('{"files":[]}')
                        response = client.get(f"/jobs/{job_id}/browser-source", headers={"Authorization": "Bearer source-test-token"})
                        self.assertEqual(response.status_code, 409)
                        self.assertIn(error, response.json()["detail"])
                        self.assertIn("Retry the archive import", response.json()["detail"])
                        self.assertNotIn("Choose the original file", response.json()["detail"])
                        self.assertTrue(saved.exists())
                        saved.unlink()
