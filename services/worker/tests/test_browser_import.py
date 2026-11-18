import asyncio
import hashlib
import io
import json
from pathlib import Path
import tempfile
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
from astropy.io import fits

from app.browser_import import original, status, start_zip, zip_chunks, zip_progress
from app.lco_downloads import DownloadCache
from app.microobservatory import FILE_ROOT, MANIFEST, Image, group_runs, import_archive

_application_root = tempfile.TemporaryDirectory()


def fixture(root, provider="lco"):
    names = [f"elp0m414-sq31-20261112-{i}-e91.fits.fz" if provider == "lco" else f"h_e_20261112_1_1_{i}_1.fits.gz" for i in range(2)]
    selected = {"id": "a" * 64, "provider": provider, "files": [{"id": i, "filename": name} for i, name in enumerate(names)]}
    (root / f"{provider}-source.json").write_text(json.dumps(selected))
    return selected, DownloadCache(root, selected, provider=provider)


class DirectoryPrefetchTests(unittest.TestCase):
    def test_validated_originals_can_transfer_before_publication_and_after_its_atomic_rename(self):
        for provider in ("lco", "liverpool"):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                selected, cache = fixture(root, provider)
                received = []
                for index, frame in enumerate(selected["files"]):
                    data = b"original" + bytes([index])
                    checksum = hashlib.sha256(data).hexdigest()
                    cache.write(frame, data, checksum)
                    partial = status(root, "running")
                    self.assertFalse(partial["complete"])
                    self.assertNotIn("zip", status(root, "queued"), "A queued retry must not advertise its previous incomplete stream")
                    self.assertEqual(len(partial["files"]), index + 1)
                    path, record = original(root, index, selected["id"])
                    self.assertEqual(path.read_bytes(), data)
                    received.append({**frame, "path": record["path"], "bytes": len(data), "sha256": checksum})
                cache.publish({**selected, "files": received})
                published = status(root, "running")
                self.assertTrue(published["complete"])
                self.assertEqual(len(published["files"]), 2)
                self.assertEqual(original(root, 0, selected["id"])[0].parent, root / "dataset/science")
                with self.assertRaises(ValueError):
                    original(root, 0, "b" * 64)
                with self.assertRaises(ValueError):
                    original(root, -1, selected["id"])

    def test_unfinished_files_and_invalid_checksum_sidecars_are_never_announced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected, cache = fixture(root)
            frame = selected["files"][0]
            cache.write(frame, b"data", hashlib.sha256(b"data").hexdigest())
            image, checksum = cache.paths(frame)
            checksum.write_text("bad")
            self.assertEqual(status(root, "running")["files"], [])
            with self.assertRaises(ValueError):
                original(root, 0, selected["id"])

    def test_authenticated_worker_endpoint_copies_only_archive_imports(self):
        from fastapi.testclient import TestClient
        from app.models import JobState, ReductionStatus
        from uuid import uuid4
        # App globals outlive a test's patch; keep their initial storage alive
        # for later endpoint tests sharing the imported app module.
        with patch.dict("os.environ", {"EXORELAY_WORK_ROOT": _application_root.name}):
            from app import main
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"EXORELAY_WORK_ROOT": directory, "EXORELAY_WORKER_TOKEN": "prefetch-test-token"}):
            job = ReductionStatus(job_id=str(uuid4()), state=JobState.RUNNING, progress=3, message="Downloading")
            root = Path(directory) / job.job_id
            root.mkdir()
            selected, cache = fixture(root)
            cache.write(selected["files"][0], b"data", hashlib.sha256(b"data").hexdigest())
            store = SimpleNamespace(path=Path(directory) / "jobs.sqlite3", get=lambda _: job)
            with patch.object(main, "store", store):
                client = TestClient(main.app)
                url = f"/jobs/{job.job_id}/browser-prefetch"
                self.assertEqual(client.get(url).status_code, 401)
                headers = {"Authorization": "Bearer prefetch-test-token"}
                self.assertEqual(client.get(url, headers=headers).json()["files"][0]["bytes"], 4)
                response = client.get(url + f"?frame=0&selection={selected['id']}", headers=headers)
                self.assertEqual(response.content, b"data")
                self.assertEqual(response.headers["x-browser-source-sha256"], hashlib.sha256(b"data").hexdigest())
                (root / "lco-source.json").unlink()
                waiting = client.get(url, headers=headers)
                self.assertEqual(waiting.status_code, 202)
                self.assertEqual(waiting.json(), {"pending": True})
                self.assertEqual(client.get(url + "?frame=0", headers=headers).status_code, 409)
                job.state = JobState.FAILED
                self.assertEqual(client.get(url, headers=headers).status_code, 409)
                job.progress = 20
                self.assertEqual(client.get(url, headers=headers).status_code, 409)

    def test_private_source_export_requires_complete_publication_during_inspection(self):
        from fastapi.testclient import TestClient
        from app.models import JobState, ReductionStatus
        from uuid import uuid4
        with patch.dict("os.environ", {"EXORELAY_WORK_ROOT": _application_root.name}):
            from app import main
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"EXORELAY_WORKER_TOKEN":"prefetch-test-token"}):
            job = ReductionStatus(job_id=str(uuid4()), state=JobState.RUNNING, progress=16, message="Inspecting")
            root = Path(directory) / job.job_id
            root.mkdir()
            selected, cache = fixture(root)
            files = []
            for index, frame in enumerate(selected["files"]):
                data = b"original" + bytes([index])
                digest = hashlib.sha256(data).hexdigest()
                cache.write(frame, data, digest)
                files.append({**frame,"path":"science/"+frame["filename"],"bytes":len(data),"sha256":digest})
            store = SimpleNamespace(path=Path(directory)/"jobs.sqlite3", get=lambda _:job)
            with patch.object(main,"store",store), patch.object(main.executions,"active",return_value=True):
                client = TestClient(main.app)
                headers = {"Authorization":"Bearer prefetch-test-token"}
                url = f"/jobs/{job.job_id}/browser-source?disk=true"
                self.assertEqual(client.get(url+"&prepare_only=true",headers=headers).status_code,409)
                cache.publish({**selected,"files":files})
                self.assertEqual(client.get(url,headers=headers).status_code,409)
                response = client.get(url+"&prepare_only=true",headers=headers)
                self.assertEqual(response.status_code,200,response.text)
                self.assertEqual(len(response.json()["files"]),2)
                job.progress = 20
                self.assertEqual(client.get(url+"&prepare_only=true",headers=headers).status_code,409)


class ZipPrefetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_import_streams_first_frame_before_last_download_and_keeps_identical_zip_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            images = [Image(FILE_ROOT + f"WASP-10261112050{i}15.FITS", f"2026-11-12T05:0{i}:15+00:00", "Main", 60, "Clear", "WASP-10", "Cecilia", "AZ", "2026-11-11", False) for i in range(2)]
            (root / MANIFEST).write_text(json.dumps(group_runs(images)[0]))
            first_sent, finish = Event(), Event()
            def download(url, **_):
                index = next(i for i, image in enumerate(images) if image.url == url)
                if index == 1:
                    first_sent.set()
                    if not finish.wait(10):
                        raise AssertionError("The client did not receive the first frame during import")
                output = io.BytesIO()
                fits.writeto(output, np.ones((4, 4), dtype=np.int16), fits.Header({"OBJECT":"WASP-10", "TELESCOP":"Cecilia", "INSTRUME":"Main", "EXPTIME":60, "FILTER":"Clear", "UT-OBS":images[index].observed_at}))
                reply = MagicMock(); reply.__enter__.return_value = reply; reply.status_code = 200; reply.iter_content.return_value = [output.getvalue()]
                return reply
            session = MagicMock(); session.__enter__.return_value = session; session.get.side_effect = download
            errors = []
            def produce():
                try:
                    import_archive(root, lambda *_: None, Event())
                except Exception as error:
                    errors.append(error)
            with patch("app.microobservatory.requests.Session", return_value=session):
                thread = Thread(target=produce); thread.start()
                try:
                    self.assertTrue(await asyncio.to_thread(first_sent.wait, 5))
                    partial = status(root, "running")
                    self.assertFalse(partial["complete"])
                    request = SimpleNamespace(is_disconnected=lambda: asyncio.sleep(0, result=False))
                    stream = zip_chunks(root, partial["zip"]["token"], request, lambda: "running")
                    first = await asyncio.wait_for(anext(stream), 2)
                    self.assertTrue(first.startswith(b"PK")); self.assertTrue(thread.is_alive())
                    finish.set()
                    received = first + b"".join([chunk async for chunk in stream])
                finally:
                    finish.set(); await asyncio.to_thread(thread.join, 10)
            self.assertFalse(errors)
            self.assertEqual(received, (root / "microobservatory.zip").read_bytes())
            self.assertTrue(status(root, "ready")["complete"])

    async def test_disconnect_or_restart_cannot_finish_a_stale_archive_stream(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".microobservatory-downloading").write_bytes(b"first")
            token = start_zip(root); zip_progress(root, token, 5)
            disconnected = False
            request = SimpleNamespace(is_disconnected=lambda: asyncio.sleep(0, result=disconnected))
            stream = zip_chunks(root, token, request, lambda: "running")
            self.assertEqual(await anext(stream), b"first")
            disconnected = True
            with self.assertRaises(StopAsyncIteration):
                await anext(stream)
            disconnected = False
            stream = zip_chunks(root, token, request, lambda: "running")
            self.assertEqual(await anext(stream), b"first")
            start_zip(root)
            with self.assertRaisesRegex(ValueError, "restarted"):
                await anext(stream)
