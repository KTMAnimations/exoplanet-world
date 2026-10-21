import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from app.browser_source import browser_source, browser_source_info


class BrowserSourceTests(unittest.TestCase):
    def test_size_preflight_reads_archive_metadata_without_building_or_hashing_a_download(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); data = root / "data"; data.mkdir()
            source = data / "input.zip"
            with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("frame.fits", b"x" * 1000)
            original = source.read_bytes()
            with patch("app.browser_source.hashlib.file_digest", side_effect=AssertionError("Must not hash")), \
                    patch("app.browser_source.tempfile.TemporaryDirectory", side_effect=AssertionError("Must not build")):
                info = browser_source_info(root, data)
                self.assertTrue(info["eligible"])
                self.assertEqual(info["source_bytes"], len(original))
                self.assertEqual(info["expanded_bytes"], 1000)
                with patch("app.browser_source.MAX_EXPANDED", 999):
                    self.assertFalse(browser_source_info(root, data)["eligible"])
                with patch("app.browser_source.MAX_SOURCE", len(original) - 1):
                    self.assertFalse(browser_source_info(root, data)["eligible"])
            self.assertEqual(source.read_bytes(), original)

    def test_lco_preflight_uses_original_file_sizes_and_includes_zip_headers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); dataset = root / "dataset"; dataset.mkdir()
            original = dataset / "frame.fits"; original.write_bytes(b"original pixels")
            info = browser_source_info(root, root / "data")
            source, _, scratch = browser_source(root, root / "data")
            try:
                self.assertEqual(info["source_bytes"], source.stat().st_size)
                self.assertEqual(info["expanded_bytes"], original.stat().st_size)
                with patch("app.browser_source.MAX_SOURCE", info["source_bytes"] - 1):
                    self.assertFalse(browser_source_info(root, root / "data")["eligible"])
            finally:
                scratch.cleanup()
            self.assertEqual(original.read_bytes(), b"original pixels")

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

    def test_large_inputs_and_external_links_fail_without_changing_originals(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); dataset = root / "dataset"; dataset.mkdir()
            original = dataset / "frame.fits"; original.write_bytes(b"large-input-bytes")
            with patch("app.browser_source.MAX_SOURCE", 8), self.assertRaises(OverflowError):
                browser_source(root, root / "data")
            self.assertEqual(original.read_bytes(), b"large-input-bytes")
            outside = root / "private.fits"; outside.write_bytes(b"private")
            try:
                (dataset / "link.fits").symlink_to(outside)
            except OSError:
                self.skipTest("Symlinks unavailable")
            with self.assertRaises(ValueError):
                browser_source(root, root / "data")
            self.assertFalse(list(root.glob("browser-source-*")))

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
                info = client.get(path + "?info=true", headers=headers)
                self.assertEqual(info.json(), {"eligible": True, "source_bytes": 8, "expanded_bytes": 8})
                response = client.get(path, headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, b"original")
                self.assertEqual(response.headers["x-browser-source-sha256"], hashlib.sha256(b"original").hexdigest())
                with patch.dict(main.diagnostics.tasks, {store.path.parent / job_id / "diagnostics.json": None}):
                    self.assertEqual(client.get(path, headers=headers).status_code, 409)
                store.update(job_id, state=JobState.RUNNING)
                self.assertEqual(client.get(path, headers=headers).status_code, 409)
