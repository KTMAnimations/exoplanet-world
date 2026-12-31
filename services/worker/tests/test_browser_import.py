import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from threading import Event, Thread, get_ident
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
from astropy.io import fits

from app.browser_import import DIRECTORY_FDS, original, status, start_zip, zip_chunks, zip_progress
from app.lco_downloads import DownloadCache
from app.microobservatory import FILE_ROOT, MANIFEST, Image, group_runs, import_archive

_application_root = tempfile.TemporaryDirectory()


def fixture(root, provider="lco"):
    names = [f"elp0m414-sq31-20261112-{i}-e91.fits.fz" if provider == "lco" else f"h_e_20261112_1_1_{i}_1.fits.gz" for i in range(2)]
    selected = {"id": "a" * 64, "provider": provider, "files": [{"id": i, "filename": name} for i, name in enumerate(names)]}
    (root / f"{provider}-source.json").write_text(json.dumps(selected))
    return selected, DownloadCache(root, selected, provider=provider)


class DirectoryPrefetchTests(unittest.TestCase):
    def test_mixed_roles_and_sparse_updates_match_portable_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = [{"id": index, "filename": f"noirlab-{index:032x}.fits.fz", "role": role}
                     for index, role in enumerate(["science", "flat", "bias", "science"])]
            selected = {"id": "b" * 64, "provider": "noirlab", "files": files}
            manifest = root / "noirlab-source.json"
            manifest.write_text(json.dumps(selected))
            self.assertEqual(status(root, "running")["files"], [])
            cache = DownloadCache(root, selected, provider="noirlab")

            def visible():
                current = status(root, "running")
                with patch("app.browser_import.DIRECTORY_FDS", False):
                    self.assertEqual(current, status(root, "running"))
                for frame in current["files"]:
                    self.assertEqual(original(root, frame["index"], selected["id"])[1], frame)
                return current["files"]

            for index in (2, 3, 1):
                data = bytes([index])
                cache.write(files[index], data, hashlib.sha256(data).hexdigest())
            self.assertEqual([(f["index"], f["role"]) for f in visible()], [(1, "flat"), (2, "bias"), (3, "science")])
            image, sidecar = cache.paths(files[2])
            sidecar.write_bytes(b"\xff" * 64)
            self.assertEqual([f["index"] for f in visible()], [1, 3])
            data = b"updated"
            digest = hashlib.sha256(data).hexdigest()
            cache.write(files[2], data, digest)
            self.assertEqual(visible()[1]["sha256"], digest)
            image.write_bytes(b"")
            self.assertEqual([f["index"] for f in visible()], [1, 3])
            files[2]["filename"] = "../" + files[2]["filename"]
            manifest.write_text(json.dumps(selected))
            with self.assertRaisesRegex(ValueError, "filename"):
                status(root, "running")

    @unittest.skipUnless(DIRECTORY_FDS, "requires no-follow directory descriptors")
    def test_directory_poll_never_follows_staging_or_sidecar_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected, cache = fixture(root)
            frame = selected["files"][0]
            cache.write(frame, b"data", hashlib.sha256(b"data").hexdigest())
            image, sidecar = cache.paths(frame)
            for path in (cache.staging, cache.science, cache.checksums, image, sidecar):
                with self.subTest(path=path.name):
                    saved = path.rename(root / "saved")
                    path.symlink_to(saved, target_is_directory=saved.is_dir())
                    self.assertEqual(status(root, "running")["files"], [])
                    with self.assertRaises(ValueError):
                        original(root, 0, selected["id"])
                    path.unlink()
                    saved.rename(path)
                    self.assertEqual(len(status(root, "running")["files"]), 1)

    @unittest.skipUnless(DIRECTORY_FDS, "requires no-follow directory descriptors")
    def test_detached_directory_is_discarded_and_descriptors_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected, cache = fixture(root)
            cache.write(selected["files"][0], b"data", hashlib.sha256(b"data").hexdigest())
            read = os.read

            def replace_role(fd, size):
                data = read(fd, size)
                cache.science.rename(root / "previous")
                cache.science.mkdir()
                return data

            with patch("app.browser_import.os.read", side_effect=replace_role), \
                    patch("app.browser_import.os.open", wraps=os.open) as opened, \
                    patch("app.browser_import.os.close", wraps=os.close) as closed:
                self.assertEqual(status(root, "running")["files"], [])
                self.assertEqual(opened.call_count, closed.call_count)
                self.assertGreater(opened.call_count, 0)
            self.assertEqual(status(root, "running")["files"], [])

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
        #keeps app storage for later tests
        with patch.dict("os.environ", {"EXOPLANET_WORLD_WORK_ROOT": _application_root.name}):
            from app import main
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"EXOPLANET_WORLD_WORK_ROOT": directory, "EXOPLANET_WORLD_WORKER_TOKEN": "prefetch-test-token"}):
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
                large = bytes(range(256)) * 4096 + b"last"
                digest = hashlib.sha256(large).hexdigest()
                cache.write(selected["files"][1], large, digest)
                frame_url = url + f"?frame=1&selection={selected['id']}"
                response = client.get(frame_url, headers=headers)
                self.assertEqual(response.content, large)
                self.assertEqual(response.headers["content-length"], str(len(large)))
                self.assertEqual(response.headers["cache-control"], "private, no-store")
                part = client.get(frame_url, headers={**headers, "Range": "bytes=524285-1048578"})
                self.assertEqual(part.status_code, 206)
                self.assertEqual(part.content, large[524285:1048579])
                self.assertEqual(part.headers["x-browser-source-sha256"], digest)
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
        with patch.dict("os.environ", {"EXOPLANET_WORLD_WORK_ROOT": _application_root.name}):
            from app import main
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"EXOPLANET_WORLD_WORKER_TOKEN":"prefetch-test-token"}):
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


class ArchiveReaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_locked_job_store_does_not_stall_other_worker_requests(self):
        from uuid import uuid4
        from httpx import ASGITransport, AsyncClient
        from app.models import JobState, ReductionStatus
        from app.store import JobStore
        with patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": _application_root.name}):
            from app import main
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                "EXOPLANET_WORLD_WORK_ROOT": directory, "EXOPLANET_WORLD_WORKER_TOKEN": "prefetch-test-token"}):
            job = str(uuid4())
            store = JobStore()
            store.create(ReductionStatus(job_id=job, state=JobState.RUNNING, progress=3, message="Downloading"))
            root = Path(directory) / job
            root.mkdir()
            selected, cache = fixture(root)
            cache.write(selected["files"][0], b"data", hashlib.sha256(b"data").hexdigest())
            loop_thread, entered = get_ident(), Event()

            def lookup(identifier):
                entered.set()
                self.assertNotEqual(get_ident(), loop_thread)
                return store.get(identifier)

            headers = {"Authorization": "Bearer prefetch-test-token"}
            with patch.object(main, "store", SimpleNamespace(path=store.path, get=lookup)):
                async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://worker", headers=headers) as client:
                    for path, expected in (("browser-prefetch", 200), ("import-preview?frame=0", 404)):
                        entered.clear()
                        with store.lock:
                            pending = asyncio.create_task(client.get(f"/jobs/{job}/{path}"))
                            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                            health = await asyncio.wait_for(client.get("/health"), 2)
                            self.assertEqual(health.json()["status"], "ok")
                            self.assertFalse(pending.done())
                        self.assertEqual((await pending).status_code, expected)


class ZipPrefetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_cancellation_lookup_runs_off_the_event_loop(self):
        loop_thread = get_ident()

        def state():
            self.assertNotEqual(get_ident(), loop_thread)
            return "cancelled"

        request = SimpleNamespace(is_disconnected=lambda: asyncio.sleep(0, result=False))
        with tempfile.TemporaryDirectory() as directory:
            stream = zip_chunks(Path(directory), "old-token", request, state)
            with self.assertRaisesRegex(ValueError, "stopped"):
                await anext(stream)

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
