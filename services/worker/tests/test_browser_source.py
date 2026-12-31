import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from app.browser_source import BROWSER_EXPANDED_LIMIT, browser_source


class BrowserSourceTests(unittest.TestCase):
    def test_expired_archive_handoff_queues_input_restore_with_the_latest_browser_workspace(self):
        from fastapi.testclient import TestClient
        from app.models import ReductionStatus, JobState
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {'EXOPLANET_WORLD_WORKER_TOKEN': 'source-test-token',
                'EXOPLANET_WORLD_WORK_ROOT': temporary + '/work', 'EXOPLANET_WORLD_DATA_ROOT': temporary + '/data'}):
            from app import main
            job_id = str(uuid4())
            queued = ReductionStatus(job_id=job_id, state=JobState.QUEUED, progress=0, message='Restoring observation inputs')
            workspace = {'version': 1, 'frames': [], 'excluded_frames': ['science/latest.fits']}
            with patch.object(main, 'store', SimpleNamespace(path=Path(temporary) / 'jobs.sqlite3')), \
                 patch.object(main.input_retention, 'status', return_value={'expired': True, 'restore': 'archive'}), \
                 patch.object(main, 'queue_input_restore', return_value=queued) as restore:
                client = TestClient(main.app)
                headers = {'Authorization': 'Bearer source-test-token'}
                response = client.get(f'/jobs/{job_id}/workspace', headers=headers)
                self.assertFalse(response.json()['source_available'])
                self.assertEqual(response.json()['source_restore'], 'archive')
                response = client.post(f'/jobs/{job_id}/workspace', headers=headers, json={'workspace': workspace, 'observer_code': 'TEST'})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['status']['state'], 'queued')
                restore.assert_called_once_with(job_id, 'TEST', workspace, account='')
                restore.reset_mock()
                account = str(uuid4())
                client.post(f'/jobs/{job_id}/workspace', headers=headers, json={'workspace': workspace, 'observer_code': 'TEST', 'account': account})
                restore.assert_called_once_with(job_id, 'TEST', workspace, account=account)

    def test_an_account_downloads_one_night_at_a_time(self):
        from fastapi.testclient import TestClient
        from app.models import ReductionStatus, JobState
        from app.store import JobStore
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {'EXOPLANET_WORLD_WORKER_TOKEN': 'source-test-token',
                'EXOPLANET_WORLD_WORK_ROOT': temporary + '/work', 'EXOPLANET_WORLD_DATA_ROOT': temporary + '/data'}):
            from app import main
            store = JobStore(); busy, waiting = str(uuid4()), str(uuid4())
            account, other = str(uuid4()), str(uuid4())
            for job in (busy, waiting):
                store.create(ReductionStatus(job_id=job, state=JobState.READY, progress=18, message='Ready'))
                (store.path.parent / job).mkdir()
                (store.path.parent / job / 'lco-source.json').write_text('{}')
            release = __import__('threading').Event()
            with patch.object(main, 'store', store), patch.object(main, 'require_capacity'), \
                 patch.object(main.input_retention, 'status', return_value={'expired': True, 'restore': 'archive'}), \
                 patch.object(main.input_retention, 'expire'), patch.object(main, '_inspect_job', side_effect=lambda request, cancelled: release.wait(5)):
                client = TestClient(main.app); headers = {'Authorization': 'Bearer source-test-token'}
                try:
                    first = client.post(f'/jobs/{busy}/inputs/restore', headers=headers, json={'observer_code': 'TEST', 'account': account})
                    self.assertEqual(first.status_code, 202)
                    second = client.post(f'/jobs/{waiting}/inputs/restore', headers=headers, json={'observer_code': 'TEST', 'account': account})
                    self.assertEqual((second.status_code, second.json()['detail']), (409, 'Waiting for your other download to finish.'))
                    self.assertEqual(store.get(waiting).state, JobState.READY)
                    third = client.post(f'/jobs/{waiting}/inputs/restore', headers=headers, json={'observer_code': 'TEST', 'account': other})
                    self.assertEqual(third.status_code, 202)
                finally:
                    release.set()
                    for job in (busy, waiting):
                        main.executions.cancel(job)

    def test_a_retried_import_waits_for_the_accounts_other_download(self):
        from fastapi.testclient import TestClient
        from app.models import ReductionStatus, JobState
        from app.store import JobStore
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {'EXOPLANET_WORLD_WORKER_TOKEN': 'source-test-token',
                'EXOPLANET_WORLD_WORK_ROOT': temporary + '/work', 'EXOPLANET_WORLD_DATA_ROOT': temporary + '/data'}):
            from app import main
            store = JobStore(); failed = str(uuid4())
            account, other = str(uuid4()), str(uuid4())
            store.create(ReductionStatus(job_id=failed, state=JobState.FAILED, progress=3, message='Download stopped'))
            (store.path.parent / failed).mkdir()
            (store.path.parent / failed / 'lco-source.json').write_text('{}')
            release = __import__('threading').Event()
            #account already has a download running
            busy = lambda executor=None, owner=None: 1 if owner == account else 0
            with patch.object(main, 'store', store), patch.object(main, 'require_capacity'), \
                 patch.object(main.input_retention, 'status', return_value={'expired': False}), \
                 patch.object(main.executions, 'count', side_effect=busy), \
                 patch.object(main, '_inspect_job', side_effect=lambda request, cancelled: release.wait(5)):
                client = TestClient(main.app); headers = {'Authorization': 'Bearer source-test-token'}
                body = {'job_id': failed, 'archive_path': f'{failed}/input.zip', 'observer_code': 'TEST', 'inspect_only': True}
                try:
                    refused = client.post('/jobs', headers=headers, json={**body, 'account': account})
                    self.assertEqual((refused.status_code, refused.json()['detail']), (409, 'Waiting for your other download to finish.'))
                    self.assertEqual(store.get(failed).state, JobState.FAILED)
                    allowed = client.post('/jobs', headers=headers, json={**body, 'account': other})
                    self.assertEqual(allowed.status_code, 202)
                    self.assertEqual(store.get(failed).state, JobState.QUEUED)
                finally:
                    release.set()
                    main.executions.cancel(failed)

    def test_native_directory_route_streams_exact_originals_without_building_an_archive(self):
        from fastapi.testclient import TestClient
        from app.models import ReductionStatus, JobState
        from app.store import JobStore
        from test_browser_lco_inputs import BrowserLcoInputTests
        from app.browser_lco_inputs import directory_source
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            'EXOPLANET_WORLD_WORK_ROOT': temporary + '/work', 'EXOPLANET_WORLD_DATA_ROOT': temporary + '/data',
            'EXOPLANET_WORLD_WORKER_TOKEN': 'source-test-token'}):
            from app import main
            store = JobStore(); job_id = str(uuid4())
            store.create(ReductionStatus(job_id=job_id, state=JobState.READY, progress=18, message='Ready'))
            root = store.path.parent / job_id; root.mkdir()
            BrowserLcoInputTests().fixture(root)
            expected = directory_source(root)
            with patch.object(main, 'store', store), patch('app.browser_source.browser_source', side_effect=AssertionError('Must not create a ZIP')):
                client = TestClient(main.app); headers = {'Authorization': 'Bearer source-test-token'}
                path = f'/jobs/{job_id}/browser-source?disk=true'
                self.assertEqual(client.get(path).status_code, 401)
                response = client.get(path, headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), expected)
                self.assertEqual(response.headers['x-browser-source-size'], str(expected['source_size']))
                for frame in expected['files']:
                    frame_path = path + f'&frame={frame["index"]}&source_sha256={expected["source_sha256"]}'
                    response = client.get(frame_path, headers=headers)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.content, (root / 'dataset' / frame['path']).read_bytes())
                    self.assertEqual(hashlib.sha256(response.content).hexdigest(), response.headers['x-browser-source-sha256'])
                    part = client.get(frame_path, headers={**headers, 'Range': 'bytes=-8'})
                    self.assertEqual(part.status_code, 206)
                    self.assertEqual(part.content, response.content[-8:])
                    self.assertEqual(part.headers['x-browser-source-sha256'], response.headers['x-browser-source-sha256'])
                    self.assertEqual(part.headers['cache-control'], 'private, no-store')
                self.assertEqual(client.get(path + '&frame=0&source_sha256=' + 'b'*64, headers=headers).status_code, 409)
                self.assertEqual(client.get(path + '&frame=10000&source_sha256=' + expected['source_sha256'], headers=headers).status_code, 409)
                self.assertFalse(list(root.glob('browser-source-*')))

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
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": temporary + "/work", "EXOPLANET_WORLD_DATA_ROOT": temporary + "/data", "EXOPLANET_WORLD_WORKER_TOKEN": "source-test-token"}):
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
                metadata = client.get(path + "?metadata_only=true", headers=headers)
                self.assertEqual(metadata.status_code, 200)
                self.assertEqual(metadata.json(), {"cached": True})
                self.assertEqual(metadata.headers["x-browser-source-size"], "8")
                self.assertEqual(metadata.headers["x-browser-source-sha256"], response.headers["x-browser-source-sha256"])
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
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": temporary + "/work", "EXOPLANET_WORLD_DATA_ROOT": temporary + "/data", "EXOPLANET_WORLD_WORKER_TOKEN": "source-test-token"}):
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


class ImportPreviewTests(unittest.TestCase):
    def test_newest_original_frame_previews_by_its_place_in_the_browser_copy(self):
        import numpy as np
        from astropy.io import fits
        from fastapi.testclient import TestClient
        from app.models import ReductionStatus, JobState
        from app.store import JobStore
        from test_browser_lco_inputs import BrowserLcoInputTests
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            'EXOPLANET_WORLD_WORK_ROOT': temporary + '/work', 'EXOPLANET_WORLD_DATA_ROOT': temporary + '/data',
            'EXOPLANET_WORLD_WORKER_TOKEN': 'source-test-token'}):
            from app import main
            store = JobStore(); job_id = str(uuid4())
            store.create(ReductionStatus(job_id=job_id, state=JobState.RUNNING, progress=5, message='Downloading frames 2 of 3'))
            root = store.path.parent / job_id; root.mkdir()
            BrowserLcoInputTests().fixture(root)
            provenance = json.loads((root / 'dataset' / 'lco-provenance.json').read_text())
            for index, record in enumerate(provenance['files']):
                frame = root / 'dataset' / record['path']
                fits.writeto(frame, np.full((64, 48), 100. + index), overwrite=True)
                record.update(bytes=frame.stat().st_size, sha256=hashlib.sha256(frame.read_bytes()).hexdigest())
            (root / 'dataset' / 'lco-provenance.json').write_text(json.dumps(provenance, separators=(',', ':')))
            with patch.object(main, 'store', store):
                client = TestClient(main.app); headers = {'Authorization': 'Bearer source-test-token'}
                self.assertEqual(client.get(f'/jobs/{job_id}/import-preview?frame=1').status_code, 401)
                response = client.get(f'/jobs/{job_id}/import-preview?frame=1', headers=headers)
                self.assertEqual(response.status_code, 200)
                preview = response.json()
                self.assertEqual((preview['index'], preview['width'], preview['height']), (1, 48, 64))
                self.assertAlmostEqual(preview['mean'], 101.)
                self.assertEqual(client.get(f'/jobs/{job_id}/import-preview?frame=3', headers=headers).status_code, 404)
                self.assertEqual(client.get(f'/jobs/{uuid4()}/import-preview?frame=0', headers=headers).status_code, 404)
                self.assertFalse(list(root.rglob('*preview*')))
