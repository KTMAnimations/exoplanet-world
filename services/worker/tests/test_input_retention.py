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
            with patch.object(main, 'store', SimpleNamespace(path=Path(folder) / 'jobs.sqlite3')), \
                 patch.dict(os.environ, {'EXOPLANET_WORLD_WORKER_TOKEN': 'expiry-status-test'}):
                client = TestClient(main.app, base_url='http://localhost')
                self.assertEqual(client.post('/storage/input-status', json=[root.name]).status_code, 401)
                headers = {'Authorization': 'Bearer expiry-status-test'}
                response = client.post('/storage/input-status', json=[root.name], headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['items'][root.name]['expires_at'], 86500)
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

    def test_one_day_without_use_expires_only_sources_and_keeps_the_observation(self):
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
            self.assertEqual(retention.expire(root, now=100 + 86400 - 1), 0)
            self.assertTrue((root / 'dataset').exists())
            removed = retention.expire(root, now=100 + 86400)
            self.assertGreater(removed, 0)
            self.assertFalse((root / 'dataset').exists())
            self.assertFalse(partial.exists())
            self.assertFalse((root / 'lco.zip').exists())
            for name in keep:
                self.assertEqual((root / name).read_text(), '{}')
            self.assertEqual(json.loads((root / 'observation-review.json').read_text()), review)
            self.assertEqual(retention.status(root)['restore'], 'archive')
            self.assertEqual(retention.expire(root, now=200000), 0)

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
                'EXORELAY_WORK_ROOT': folder + '/work', 'EXORELAY_DATA_ROOT': folder + '/data'}):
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
                'EXORELAY_WORK_ROOT': folder + '/work', 'EXORELAY_DATA_ROOT': folder + '/data'}):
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

    def test_a_browser_releasing_an_idle_copy_leaves_its_review_without_downloading_the_night_again(self):
        import io
        import zipfile
        import numpy as np
        from astropy.io import fits
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                'EXORELAY_WORK_ROOT': folder + '/work', 'EXORELAY_DATA_ROOT': folder + '/data'}):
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
                browser = export_workspace(root); browser['excluded_frames'] = ['science/2.fits']
                (root / 'lco-source.json').write_text('{}')  # An archive night can be fetched again later.
                retention.write(root / retention.MARKER, {'last_used_at': 1})
                main.cleanup_inactive_inputs()
                self.assertEqual(retention.status(root)['restore'], 'archive')
                with patch.object(main, 'submit_job') as submitted:
                    with self.assertRaises(main.HTTPException):
                        main.accept_workspace(UUID(job), None, {'workspace': {'version': 2}, 'defer': True})
                    self.assertFalse((root / 'execution-handoff.json').exists())
                    released = main.accept_workspace(UUID(job), None, {'workspace': browser, 'defer': True, 'observer_code': 'TEST'})
                    submitted.assert_not_called()
                    self.assertEqual(released['status']['state'], 'ready')
                    self.assertEqual(json.loads((root / 'execution-handoff.json').read_text())['excluded_frames'], ['science/2.fits'])
                    self.assertTrue(retention.status(root)['expired'])
                    # Opening it later restores the night; an ordinary hand-back still does so at once.
                    main.accept_workspace(UUID(job), None, {'workspace': browser, 'observer_code': 'TEST'})
                    submitted.assert_called_once()

    def test_expiry_skips_active_jobs_and_aids_but_can_clean_unrelated_idle_jobs(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'EXORELAY_WORK_ROOT': folder}):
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

    def test_opening_stale_inputs_expires_before_touch_and_restore_reuses_same_cancelled_id(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'EXORELAY_WORK_ROOT': folder}):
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
