import hashlib
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from app import input_retention as retention
from app.models import JobState, ObservationMetadata, ReductionRequest, ReductionStatus
from app.store import JobStore
from test_execution_workspace import review_at, solved
from app.execution_workspace import export_workspace
from app.frame_exclusions import save_exclusions, load_exclusions
from app.reference_context import review_revision


class InputRetentionTests(unittest.TestCase):
    def test_batched_list_status_is_authenticated_bounded_and_never_extends_retention(self):
        from types import SimpleNamespace
        from fastapi.testclient import TestClient
        from app import main
        with tempfile.TemporaryDirectory() as folder:
            root, _ = self.observation(folder)
            before = (root / retention.MARKER).read_bytes()
            with patch.dict(os.environ, {'EXOPLANET_WORLD_WORKER_TOKEN': 'expiry-status-test', 'EXOPLANET_WORLD_WORK_ROOT': folder}), \
                 patch.object(main, 'store', JobStore()):
                client = TestClient(main.app, base_url='http://localhost')
                self.assertEqual(client.post('/storage/input-status', json=[root.name]).status_code, 401)
                headers = {'Authorization': 'Bearer expiry-status-test'}
                response = client.post('/storage/input-status', json=[root.name], headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['items'][root.name]['expires_at'], 21700)
                self.assertEqual((root / retention.MARKER).read_bytes(), before)
                self.assertTrue((root / 'dataset').exists())
                self.assertEqual(client.post('/storage/input-status', json=[root.name] * 101, headers=headers).status_code, 422)
                self.assertEqual(client.post('/storage/input-status', json=['../private'], headers=headers).status_code, 422)

    def observation(self, folder):
        root = Path(folder) / str(uuid4())
        review = review_at(root)
        for frame in review['frames']:
            path = root / 'dataset' / frame['path']
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'original FITS pixels')
        retention.write(root / retention.MARKER, {'last_used_at': 100})
        return root, review

    def test_offload_requires_idle_verified_archive_and_saves_browser_review(self):
        from fastapi.testclient import TestClient
        from app import main
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                "EXOPLANET_WORLD_WORK_ROOT": folder, "EXOPLANET_WORLD_WORKER_TOKEN": "offload-test"}):
            root, review = self.observation(folder)
            store = JobStore()
            store.create(ReductionStatus(job_id=root.name, state=JobState.READY, progress=18, message="Review"))
            url = f"/jobs/{root.name}/inputs/offload"
            with patch.object(main, "store", store):
                client = TestClient(main.app, base_url="http://localhost")
                self.assertEqual(client.post(url, json={}).status_code, 401)
                client.headers["Authorization"] = "Bearer offload-test"
                self.assertEqual(client.post(url, json={}).status_code, 409)
                source = root / "lco-source.json"
                retention.write(source, {"id": "broken", "files": []})
                self.assertEqual(client.post(url, json={}).status_code, 409)
                ids = list(range(len(review["frames"])))
                retention.write(source, {"id": hashlib.sha256(json.dumps(ids).encode()).hexdigest(),
                                "query": {"target": "star", "start": "2026-01-01"}, "files": [{"id": i} for i in ids]})
                with main.job_lock:
                    self.assertEqual(client.post(url, json={}).status_code, 409)
                self.assertEqual(client.post(url, json={"workspace": {"version": 9}}).status_code, 409)
                self.assertTrue((root / "dataset").exists())
                transfer = export_workspace(root)
                transfer["excluded_frames"] = [review["frames"][0]["path"]]
                response = client.post(url, json={"workspace": transfer})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()["expired"])
                self.assertEqual(response.json()["restore"], "archive")
                self.assertFalse((root / "dataset").exists())
                self.assertTrue(source.exists())
                self.assertEqual(json.loads((root / "input-restore-workspace.json").read_text())["excluded_frames"],
                                 transfer["excluded_frames"])
                self.assertEqual(client.post(url, json={}).status_code, 200)

    def test_quota_recovery_keeps_active_and_recent_inputs_and_protects_review(self):
        from fastapi.testclient import TestClient
        from app import main
        import time
        for state in (JobState.READY, JobState.FAILED, JobState.RUNNING):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                    "EXOPLANET_WORLD_WORK_ROOT": folder, "EXOPLANET_WORLD_WORKER_TOKEN": "quota-test"}):
                root, review = self.observation(folder)
                store = JobStore()
                store.create(ReductionStatus(job_id=root.name, state=state, progress=18, message="Review"))
                ids = list(range(len(review["frames"])))
                source = root / "lco-source.json"
                retention.write(source, {"id": hashlib.sha256(json.dumps(ids).encode()).hexdigest(),
                                "query": {"target": "star", "start": "2026-01-01"}, "files": [{"id": i} for i in ids]})
                if state == JobState.FAILED:
                    (root / "observation-review.json").unlink()
                with patch.object(main, "store", store):
                    client = TestClient(main.app, base_url="http://localhost")
                    client.headers["Authorization"] = "Bearer quota-test"
                    url = f"/jobs/{root.name}/inputs/offload"
                    def reclaim():
                        return client.post(url, json={"reclaim": True})
                    retention.touch(root)
                    self.assertEqual(reclaim().status_code, 409)
                    retention.write(root / retention.MARKER, {"last_used_at": time.time() - 301})
                    with patch.object(main, "input_tasks_active", return_value=True):
                        self.assertEqual(reclaim().status_code, 409)
                    self.assertTrue((root / "dataset").exists())
                    if state == JobState.RUNNING:
                        self.assertEqual(reclaim().status_code, 409)
                        self.assertTrue((root / "dataset").exists())
                        continue
                    if state == JobState.FAILED:
                        self.assertEqual(client.post(url, json={}).status_code, 409)
                    response = reclaim()
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertTrue(response.json()["expired"])
                    self.assertEqual(response.json()["restore"], "archive")
                    self.assertEqual(retention.held_bytes(root), 0)
                    self.assertTrue(source.exists())
                    self.assertEqual(store.get(root.name).state, state)
                    if state == JobState.READY:
                        self.assertTrue((root / "input-restore-workspace.json").exists())

    def test_six_hours_without_use_expires_only_sources_and_keeps_the_observation(self):
        with tempfile.TemporaryDirectory() as folder:
            root, review = self.observation(folder)
            keep = ['output/report.txt', 'output/plot.png', 'previous-attempts/result.txt',
                    'reduction-selection.json', 'observing-setup.json', 'planet-identity.json']
            for name in keep:
                path = root / name; path.parent.mkdir(exist_ok=True); path.write_text('{}')
            retention.write(root / 'lco-source.json', {'selected': [1, 2, 3]})
            partial = root / ('.lco-downloading-' + 'a' * 64)
            partial.mkdir(); (partial / 'partial.fits').write_bytes(b'partial')
            (root / 'lco.zip').write_bytes(b'archive')
            self.assertEqual(retention.IDLE_SECONDS, 6 * 3600)
            self.assertEqual(retention.expire(root, now=100 + 21600 - 1), 0)
            self.assertTrue((root / 'dataset').exists())
            removed = retention.expire(root, now=100 + 21600)
            self.assertGreater(removed, 0)
            self.assertFalse((root / 'dataset').exists())
            self.assertFalse(partial.exists())
            self.assertFalse((root / 'lco.zip').exists())
            for name in keep:
                self.assertEqual((root / name).read_text(), '{}')
            self.assertEqual(json.loads((root / 'observation-review.json').read_text()), review)
            self.assertEqual(retention.status(root)['restore'], 'archive')
            self.assertEqual(retention.expire(root, now=200000), 0)

    def test_a_finished_reduction_releases_its_frames_after_an_hour_and_unreduced_data_after_six(self):
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': folder, 'EXOPLANET_WORLD_WORKER_TOKEN': 'finished-test'}):
            from app import main
            store = JobStore()
            roots = {}
            for state in [JobState.SUCCEEDED, JobState.READY, JobState.FAILED]:
                roots[state], _ = self.observation(folder)
                (roots[state] / 'output').mkdir(); (roots[state] / 'output' / 'report.txt').write_text('result')
                store.create(ReductionStatus(job_id=roots[state].name, state=state, progress=100, message='Saved'))
            self.assertEqual(retention.idle_seconds(JobState.SUCCEEDED), 3600)
            self.assertEqual({retention.idle_seconds(state) for state in [JobState.READY, JobState.FAILED, JobState.CANCELLED, 'ready', None]}, {21600})
            headers = {'Authorization': 'Bearer finished-test'}
            with patch.object(main, 'store', store):
                items = TestClient(main.app, base_url='http://localhost').post('/storage/input-status', json=[root.name for root in roots.values()], headers=headers).json()['items']
                self.assertEqual(items[roots[JobState.SUCCEEDED].name]['expires_at'], 3700)
                self.assertEqual(items[roots[JobState.READY].name]['expires_at'], 21700)
                with patch.object(retention.time, 'time', return_value=100 + 3599):
                    self.assertEqual(main.cleanup_inactive_inputs().get('expired_jobs'), 0)
                with patch.object(retention.time, 'time', return_value=100 + 3600):
                    self.assertEqual(main.cleanup_inactive_inputs()['expired_jobs'], 1)
                finished = roots[JobState.SUCCEEDED]
                self.assertFalse((finished / 'dataset').exists())
                self.assertEqual((finished / 'output' / 'report.txt').read_text(), 'result')
                self.assertTrue(retention.status(finished)['expired'])
                self.assertTrue((roots[JobState.READY] / 'dataset').exists() and (roots[JobState.FAILED] / 'dataset').exists())
                with patch.object(retention.time, 'time', return_value=100 + 21599):
                    self.assertEqual(main.cleanup_inactive_inputs().get('expired_jobs'), 0)
                with patch.object(retention.time, 'time', return_value=100 + 21600):
                    self.assertEqual(main.cleanup_inactive_inputs()['expired_jobs'], 2)

    def test_a_finished_refit_keeps_its_report_for_the_full_day(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': folder}):
            from app import main
            store = JobStore()
            root = Path(folder) / str(uuid4())
            root.mkdir(); (root / 'refit-input.txt').write_text('#TYPE=EXOPLANET')
            retention.write(root / retention.MARKER, {'last_used_at': 100})
            store.create(ReductionStatus(job_id=root.name, state=JobState.SUCCEEDED, progress=100, message='Saved'))
            self.assertEqual(retention.idle_seconds(JobState.SUCCEEDED, root), 86400)
            with patch.object(main, 'store', store):
                with patch.object(retention.time, 'time', return_value=100 + 86399):
                    self.assertEqual(main.cleanup_inactive_inputs()['expired_jobs'], 0)
                self.assertTrue((root / 'refit-input.txt').exists())
                with patch.object(retention.time, 'time', return_value=100 + 86400):
                    self.assertEqual(main.cleanup_inactive_inputs()['expired_jobs'], 1)

    def test_held_source_bytes_count_only_what_expiry_removes_and_reading_them_changes_nothing(self):
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': folder, 'EXOPLANET_WORLD_WORKER_TOKEN': 'usage-test'}):
            from app import main
            root, review = self.observation(folder)
            other, _ = self.observation(folder)
            frames = len(review['frames']) * len(b'original FITS pixels')
            self.assertEqual(retention.held_bytes(root), frames)
            (root / 'output').mkdir(); (root / 'output' / 'report.txt').write_bytes(b'x' * 1000)
            partial = root / ('.lco-downloading-' + 'a' * 64)
            partial.mkdir(); (partial / 'partial.fits').write_bytes(b'partial')
            (root / 'lco.zip').write_bytes(b'archive')
            unknown = root / '.lco-downloading-notes'
            unknown.mkdir(); (unknown / 'kept.txt').write_bytes(b'y' * 500)
            held = frames + len(b'partial') + len(b'archive')
            self.assertEqual(retention.held_bytes(root), held)
            before = (root / retention.MARKER).read_bytes()
            headers = {'Authorization': 'Bearer usage-test'}
            with patch.object(main, 'store', JobStore()):
                client = TestClient(main.app, base_url='http://localhost')
                self.assertEqual(client.post('/storage/input-usage', json=[root.name]).status_code, 401)
                usage = lambda ids: client.post('/storage/input-usage', json=ids, headers=headers)
                self.assertEqual(usage([root.name]).json(), {'bytes': held})
                self.assertEqual(usage([root.name, other.name, root.name, str(uuid4())]).json(), {'bytes': held + frames})
                self.assertEqual(usage([]).json(), {'bytes': 0})
                self.assertEqual(usage(['../private']).status_code, 422)
                self.assertEqual(usage([root.name] * 501).status_code, 422)
            self.assertEqual((root / retention.MARKER).read_bytes(), before)
            #expiry removes the same bytes
            self.assertEqual(retention.expire(root, now=100 + 86400), held)
            self.assertEqual(retention.held_bytes(root), 0)
            self.assertTrue((unknown / 'kept.txt').exists())
            self.assertEqual(retention.held_bytes(Path(folder) / 'missing'), 0)

    def test_activity_extends_expiry_but_status_polling_and_expired_touches_do_not(self):
        with tempfile.TemporaryDirectory() as folder:
            root, _ = self.observation(folder)
            retention.status(root); retention.status(root)
            self.assertEqual(retention.record(root)['last_used_at'], 100)
            retention.touch(root, now=80000)
            self.assertEqual(retention.expire(root, now=86500), 0)
            retention.expire(root, now=80000 + 86400)
            before = retention.record(root)
            self.assertTrue(retention.touch(root, now=200000)['expired'])
            self.assertEqual(retention.record(root), before)

    def test_restoring_archive_preserves_revision_exclusions_and_validated_wcs(self):
        for archive in ['lco', 'microobservatory']:
            with self.subTest(archive=archive), tempfile.TemporaryDirectory() as folder:
                root, review = self.observation(folder)
                provenance = {'files': [{'path': frame['path'], 'sha256': hashlib.sha256(b'original FITS pixels').hexdigest()} for frame in review['frames']]}
                retention.write(root / 'dataset' / f'{archive}-provenance.json', provenance)
                setup = {'latitude': 12.3, 'longitude': 45.6, 'instrument': 'custom'}
                retention.write(root / 'observing-setup.json', setup)
                retention.write(root / 'plate-solve-original.json', solved(review))
                save_exclusions(root, review, review_revision(review), ['science/1.fits'])
                before = export_workspace(root)
                retention.expire(root, now=86500)
                (root / 'dataset').mkdir()
                for frame in review['frames']:
                    path = root / 'dataset' / frame['path']; path.parent.mkdir(exist_ok=True)
                    path.write_bytes(b'original FITS pixels')
                retention.write(root / 'observing-setup.json', {'latitude': 0})
                retention.finish_restore(root, review)
                self.assertEqual(json.loads((root / 'observing-setup.json').read_text()), setup)
                after = export_workspace(root)
                self.assertFalse(retention.status(root)['expired'])
                self.assertEqual(after['revision'], before['revision'])
                from astropy.io import fits
                from astropy.wcs import WCS
                import numpy as np
                old_wcs = WCS(fits.Header.fromstring(before['solutions'][0]['wcs_header'])).celestial
                new_wcs = WCS(fits.Header.fromstring(after['solutions'][0]['wcs_header'])).celestial
                np.testing.assert_allclose(new_wcs.all_pix2world([[0, 0], [64, 48]], 0), old_wcs.all_pix2world([[0, 0], [64, 48]], 0), atol=1e-10)
                self.assertEqual(load_exclusions(root, review, review_revision(review)), ['science/1.fits'])

    def test_restore_verifies_saved_hashes_without_reading_unchanged_imports_twice(self):
        from app.file_integrity_receipts import VerifiedInputs
        with tempfile.TemporaryDirectory() as folder:
            root, review = self.observation(folder)
            receipts = VerifiedInputs(root)
            files = []
            for frame in review['frames']:
                with (root / 'dataset' / frame['path']).open('rb') as stream:
                    files.append({'path': frame['path'], 'sha256': receipts.digest(stream)})
            receipts.flush()
            retention.write(root / 'input-provenance.json', {'files': files})
            with patch('app.file_integrity_receipts.file_sha256', side_effect=AssertionError('reread')), \
                 patch('hashlib.file_digest', side_effect=AssertionError('reread')):
                retention.finish_restore(root, review)
                files[-1]['sha256'] = 'b' * 64
                retention.write(root / 'input-provenance.json', {'files': files})
                with self.assertRaisesRegex(ValueError, 'pixels changed'):
                    retention.finish_restore(root, review)

    def test_restore_rechecks_changed_files_and_rejects_replacement_during_validation(self):
        from app.file_integrity import file_sha256
        from app.file_integrity_receipts import VerifiedInputs
        for change in ('rewrite', 'replace', 'corrupt receipt', 'during check'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as folder:
                root, review = self.observation(folder)
                name = review['frames'][0]['path']
                path = root / 'dataset' / name
                saved = path.stat()
                receipts = VerifiedInputs(root)
                with path.open('rb') as stream:
                    digest = receipts.digest(stream)
                receipts.flush()
                retention.write(root / 'input-provenance.json', {'files': [{'path': name, 'sha256': digest}]})
                retention.write(root / retention.MARKER, {'expired_at': 100, 'last_used_at': 100})

                def replace():
                    other = path.with_suffix('.new')
                    other.write_bytes(b'modified FITS pixels')
                    os.utime(other, ns=(saved.st_atime_ns, saved.st_mtime_ns))
                    other.replace(path)

                if change == 'replace':
                    replace()
                elif change == 'during check':
                    original = VerifiedInputs.digest

                    def swap(cache, stream):
                        result = original(cache, stream)
                        replace()
                        return result

                    with patch.object(VerifiedInputs, 'digest', swap), self.assertRaisesRegex(ValueError, 'pixels changed'):
                        retention.finish_restore(root, review)
                    self.assertTrue(retention.status(root)['expired'])
                    continue
                elif change == 'corrupt receipt':
                    receipts.path.write_text('{')
                    retention.write(root / 'input-provenance.json', {'files': [{'path': name, 'sha256': 'c' * 64}]})
                else:
                    path.write_bytes(b'modified FITS pixels')
                    os.utime(path, ns=(saved.st_atime_ns, saved.st_mtime_ns))
                self.assertEqual(path.stat().st_size, saved.st_size)
                with patch('app.file_integrity_receipts.file_sha256', wraps=file_sha256) as read, \
                     self.assertRaisesRegex(ValueError, 'pixels changed'):
                    retention.finish_restore(root, review)
                read.assert_called_once()
                self.assertTrue(retention.status(root)['expired'])

    def test_changed_archive_pixels_cannot_reuse_existing_selections(self):
        with tempfile.TemporaryDirectory() as folder:
            root, review = self.observation(folder)
            retention.write(root / 'dataset' / 'microobservatory-provenance.json', {'files': [
                {'path': review['frames'][0]['path'], 'sha256': 'a' * 64}]})
            retention.expire(root, now=86500)
            (root / 'dataset' / 'science').mkdir(parents=True)
            (root / 'dataset' / review['frames'][0]['path']).write_bytes(b'changed pixels')
            with self.assertRaisesRegex(ValueError, 'pixels changed'):
                retention.finish_restore(root, review)
            self.assertTrue(retention.status(root)['expired'])

    def test_symlinks_and_unknown_staging_directories_are_never_followed(self):
        with tempfile.TemporaryDirectory() as folder:
            root, _ = self.observation(folder)
            outside = Path(folder) / 'outside'; outside.mkdir(); (outside / 'input').write_text('keep')
            (root / 'science-input').symlink_to(outside, target_is_directory=True)
            unknown = root / '.lco-downloading-unknown'; unknown.mkdir(); (unknown / 'keep').touch()
            retention.expire(root, now=86500)
            self.assertEqual((outside / 'input').read_text(), 'keep')
            self.assertTrue((unknown / 'keep').exists())

    def test_expired_completed_lco_retains_setup_for_submission_without_pixels(self):
        from app.observing_setup import refresh_lco_setup
        with tempfile.TemporaryDirectory() as folder:
            root, _ = self.observation(folder)
            setup = {'instrument': 'lco', 'lco': {'ORIGIN': 'LCOGT', 'INSTRUME': 'fa01'}}
            retention.write(root / 'observing-setup.json', setup)
            retention.write(root / 'reduction-selection.json', {'staged_frames': [{'source': 'science/0.fits'}]})
            with patch('app.observing_setup.refresh_lco_setup', return_value=setup) as refresh:
                retention.expire(root, now=86500)
                refresh.assert_called_once_with(root)
            self.assertEqual(refresh_lco_setup(root), setup)

    def test_a_failed_restore_keeps_its_recent_partial_inputs_until_another_idle_day(self):
        with tempfile.TemporaryDirectory() as folder:
            root, _ = self.observation(folder)
            retention.expire(root, now=86500)
            marker = retention.record(root); marker['last_used_at'] = 90000
            retention.write(root / retention.MARKER, marker)
            (root / 'dataset').mkdir(); (root / 'dataset' / 'partial.fits').write_bytes(b'partial')
            self.assertEqual(retention.expire(root, now=90001), 0)
            self.assertTrue((root / 'dataset' / 'partial.fits').exists())
            self.assertGreater(retention.expire(root, now=90000 + 86400), 0)

    def test_actual_custom_zip_can_be_reinspected_under_the_same_id_after_expiry(self):
        import io
        import zipfile
        import numpy as np
        from astropy.io import fits
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                'EXOPLANET_WORLD_WORK_ROOT': folder + '/work', 'EXOPLANET_WORLD_DATA_ROOT': folder + '/data'}):
            from app import main
            store = JobStore(); job = str(uuid4()); root = store.path.parent / job
            source = Path(folder) / 'data' / job; source.mkdir(parents=True)
            with zipfile.ZipFile(source / 'input.zip', 'w') as archive:
                for i in range(3):
                    image = io.BytesIO()
                    fits.writeto(image, np.ones((96, 128), dtype=np.float32), fits.Header({
                        'OBJECT': 'CoRoT-2', 'TELESCOP': 'Test', 'DATE-OBS': f'2026-10-21T00:0{i}:00', 'EXPTIME': 60}))
                    archive.writestr(f'science/{i}.fits', image.getvalue())
            request = ReductionRequest(job_id=job, archive_path=f'{job}/input.zip', inspect_only=True, observer_code='TEST')
            store.create(ReductionStatus(job_id=job, state=JobState.QUEUED, progress=0, message='Inspecting'))
            with patch.object(main, 'store', store):
                main._inspect_job(request, Event())
                self.assertEqual(store.get(job).state, JobState.READY)
                review = json.loads((root / 'observation-review.json').read_text())
                save_exclusions(root, review, review_revision(review), ['science/1.fits'])
                retention.write(root / retention.MARKER, {'last_used_at': 1})
                main.cleanup_inactive_inputs()
                self.assertFalse((root / 'dataset').exists())
                with patch.object(main, 'submit_job'):
                    main.queue_input_restore(job, 'TEST')
                main._inspect_job(request, Event())
                self.assertEqual(store.get(job).state, JobState.READY, store.get(job).error)
                self.assertFalse(retention.status(root)['expired'])
                self.assertEqual(json.loads((root / 'observation-review.json').read_text()), review)
                self.assertEqual(load_exclusions(root, review, review_revision(review)), ['science/1.fits'])

    def test_latest_browser_workspace_is_applied_after_the_old_server_workspace_is_restored(self):
        import io
        import zipfile
        import numpy as np
        from astropy.io import fits
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                'EXOPLANET_WORLD_WORK_ROOT': folder + '/work', 'EXOPLANET_WORLD_DATA_ROOT': folder + '/data'}):
            from app import main
            store = JobStore(); job = str(uuid4()); root = store.path.parent / job
            source = Path(folder) / 'data' / job; source.mkdir(parents=True)
            with zipfile.ZipFile(source / 'input.zip', 'w') as archive:
                for index in range(3):
                    image = io.BytesIO()
                    fits.writeto(image, np.ones((96, 128), dtype=np.float32), fits.Header({
                        'OBJECT': 'CoRoT-2', 'TELESCOP': 'Test', 'DATE-OBS': f'2026-10-21T00:0{index}:00', 'EXPTIME': 60}))
                    archive.writestr(f'science/{index}.fits', image.getvalue())
            request = ReductionRequest(job_id=job, archive_path=f'{job}/input.zip', inspect_only=True, observer_code='TEST')
            store.create(ReductionStatus(job_id=job, state=JobState.QUEUED, progress=0, message='Inspecting'))
            with patch.object(main, 'store', store):
                main._inspect_job(request, Event())
                review = json.loads((root / 'observation-review.json').read_text())
                save_exclusions(root, review, review_revision(review), ['science/1.fits'])
                browser = export_workspace(root); browser['excluded_frames'] = ['science/2.fits']
                retention.write(root / retention.MARKER, {'last_used_at': 1})
                main.cleanup_inactive_inputs()
                with patch.object(main, 'submit_job'):
                    main.queue_input_restore(job, 'TEST', browser)
                self.assertTrue((root / 'execution-handoff.json').is_file())
                main._inspect_job(request, Event())
                self.assertEqual(store.get(job).state, JobState.READY, store.get(job).error)
                self.assertEqual(load_exclusions(root, review, review_revision(review)), ['science/2.fits'])
                self.assertFalse((root / 'execution-handoff.json').exists())

    def test_expiry_skips_active_jobs_and_aids_but_can_clean_unrelated_idle_jobs(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': folder}):
            from app import main
            store = JobStore()
            jobs = []
            for state in [JobState.READY, JobState.FAILED, JobState.CANCELLED, JobState.RUNNING, JobState.QUEUED, JobState.READY]:
                root, _ = self.observation(folder); jobs.append(root)
                store.create(ReductionStatus(job_id=root.name, state=state, progress=18, message='Saved'))
            with patch.object(main, 'store', store), patch.object(main.executions, 'active', side_effect=lambda job: job == jobs[0].name), \
                    patch.dict(main.frame_preparation.tasks, {jobs[-1] / 'frame-preparation.json': Event()}):
                result = main.cleanup_inactive_inputs()
            self.assertEqual(result['expired_jobs'], 2)
            for index, root in enumerate(jobs):
                self.assertEqual((root / 'dataset').exists(), index not in (1, 2))

    def test_expiry_takes_the_worker_locks_one_observation_at_a_time(self):
        from threading import Lock

        class CountingLock:
            def __init__(self, refuse=()):
                self.inner, self.calls, self.refuse = Lock(), 0, set(refuse)
            def acquire(self, blocking=True, timeout=-1):
                self.calls += 1
                return False if self.calls in self.refuse else self.inner.acquire(blocking, timeout)
            def release(self):
                self.inner.release()
            def locked(self):
                return self.inner.locked()

        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': folder}):
            from app import main
            store = JobStore()
            roots = []
            for _ in range(3):
                root, _ = self.observation(folder); roots.append(root)
                store.create(ReductionStatus(job_id=root.name, state=JobState.READY, progress=18, message='Saved'))
            held = []
            expire = retention.expire

            def watched(root, **kwargs):
                held.append(main.job_lock.locked())
                return expire(root, **kwargs)

            lock = CountingLock()
            with patch.object(main, 'store', store), patch.object(main, 'job_lock', lock), patch.object(main.input_retention, 'expire', watched):
                result = main.cleanup_inactive_inputs()
                self.assertEqual(result['expired_jobs'], 3)
                self.assertEqual(lock.calls, 3, 'one turn per observation, not one for the whole pass')
                self.assertEqual(held, [True, True, True], 'each expiry still runs under the locks')
                self.assertFalse(lock.locked())
                #expired observations skip locks
                main.cleanup_inactive_inputs()
                self.assertEqual(lock.calls, 3)

            store2 = JobStore()
            more = []
            for _ in range(3):
                root, _ = self.observation(folder); more.append(root)
                store2.create(ReductionStatus(job_id=root.name, state=JobState.READY, progress=18, message='Saved'))
            #busy lock skips only that observation
            with patch.object(main, 'store', store2), patch.object(main, 'job_lock', CountingLock(refuse={2})):
                result = main.cleanup_inactive_inputs()
            self.assertEqual((result['expired_jobs'], result['busy_jobs']), (2, 1))
            self.assertEqual(sum((root / 'dataset').exists() for root in more), 1)

    def test_opening_stale_inputs_expires_before_touch_and_restore_reuses_same_cancelled_id(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': folder}):
            from app import main
            store = JobStore(); root, review = self.observation(folder)
            retention.write(root / 'lco-source.json', {'selected': [123]})
            store.create(ReductionStatus(job_id=root.name, state=JobState.CANCELLED, progress=8, message='Cancelled'))
            with patch.object(main, 'store', store), patch.object(main, 'submit_job') as submit:
                opened = main.observation_input_touch(UUID(root.name), None)
                self.assertTrue(opened['expired'])
                queued = main.queue_input_restore(root.name, 'TEST')
                self.assertEqual(queued.state, JobState.QUEUED)
                self.assertEqual(queued.job_id, root.name)
                self.assertEqual(submit.call_args.args[2].job_id, root.name)
                def imported(path, *_args):
                    (path / 'dataset').mkdir()
                    for frame in review['frames']:
                        pixel = path / 'dataset' / frame['path']; pixel.parent.mkdir(exist_ok=True); pixel.write_bytes(b'original FITS pixels')
                    retention.write(path / 'observation-review.json', review)
                metadata = ObservationMetadata(target='WASP-12 b', telescope='Test', observed_at='2026-10-21', frame_count=3, initialization_path='inits.json')
                with patch.object(main, 'import_lco', side_effect=imported), patch.object(main, 'inspect_observation', return_value=metadata):
                    main._inspect_job(ReductionRequest(job_id=root.name, archive_path=f'{root.name}/input.zip', inspect_only=True), Event())
                self.assertEqual(store.get(root.name).state, JobState.READY)
                self.assertFalse(retention.status(root)['expired'])
                self.assertEqual(json.loads((root / 'observation-review.json').read_text()), review)


if __name__ == '__main__':
    unittest.main()
