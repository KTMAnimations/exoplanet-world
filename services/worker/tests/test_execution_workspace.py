"""Execution handoffs preserve original-frame identity and solved WCS."""
from copy import deepcopy
import hashlib
import json
import os
from types import SimpleNamespace
from threading import Event
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS

from app.execution_workspace import export_workspace, import_workspace, write_json
from app.frame_exclusions import save_exclusions, load_exclusions
from app.reference_context import review_revision


def review_at(root, prefix='science'):
    (root / 'dataset').mkdir(parents=True)
    review = {'color_review_version': 1, 'frames': [
        {'path': f'{prefix}/{i}.fits', 'width': 128, 'height': 96,
         'observed_at': f'2026-10-21T00:0{i}:00', 'error': None} for i in range(3)]}
    write_json(root / 'observation-review.json', review)
    return review


def solved(review):
    wcs = WCS(naxis=2)
    wcs.wcs.crpix = [64, 48]
    wcs.wcs.cdelt = [-1.1 / 3600, 1.1 / 3600]
    wcs.wcs.crval = [120., 30.]
    wcs.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    header = wcs.to_header().tostring()
    return {'state': 'succeeded', 'reference_file': review['frames'][0]['path'],
            'frame_review_revision': review_revision(review), 'planet_name': 'WASP-12 b',
            'width': 128, 'height': 96, 'solver': 'local-astrometry.net', 'calibrated': True,
            'geometry_preserved': True, 'wcs_header': header,
            'wcs_sha256': hashlib.sha256(header.encode()).hexdigest(),
            'markers': [{'kind': 'catalog-target', 'pixel': [12, 24]}]}


class ExecutionWorkspaceTests(unittest.TestCase):
    def test_server_browser_server_roundtrip_preserves_wcs_and_exclusions_without_resolving(self):
        with tempfile.TemporaryDirectory() as temporary:
            server, browser, returned = [Path(temporary) / name for name in ('server', 'browser', 'returned')]
            review = review_at(server, 'original/science')
            other = review_at(browser, 'export/science')
            final = review_at(returned, 'science')
            original = solved(review)
            write_json(server / 'plate-solve-test.json', original)
            save_exclusions(server, review, review_revision(review), [review['frames'][1]['path']])
            transfer = export_workspace(server)
            self.assertEqual(len(transfer['solutions']), 1)
            import_workspace(browser, transfer, browser=True)
            files = list(browser.glob('browser-wcs-*.json'))
            self.assertEqual(len(files), 2, 'Raw and calibrated views retain the solved geometry')
            for file in files:
                saved = json.loads(file.read_text())
                self.assertEqual(saved['reference_file'], other['frames'][0]['path'])
                self.assertEqual(saved['markers'], [], 'Regenerate scientific identifications from WCS')
                self.assertEqual(saved['wcs_sha256'], original['wcs_sha256'])
            import_workspace(returned, export_workspace(browser))
            saved = json.loads(next(returned.glob('plate-solve-*.json')).read_text())
            self.assertEqual(saved['solver'], 'local-astrometry.net')
            self.assertEqual(saved['frame_review_revision'], review_revision(final))
            self.assertEqual(load_exclusions(returned, final, review_revision(final)), ['science/1.fits'])
            restored = WCS(fits.getheader(next(returned.glob('plate-solve-*.fits')))).celestial
            before = WCS(fits.Header.fromstring(original['wcs_header'])).celestial
            np.testing.assert_allclose(restored.all_pix2world([[0, 0], [64, 48], [127, 95]], 0),
                                       before.all_pix2world([[0, 0], [64, 48], [127, 95]], 0), atol=1e-10)

    def test_mismatched_or_malformed_transfers_fail_before_changing_existing_review(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            review = review_at(root)
            save_exclusions(root, review, review_revision(review), ['science/2.fits'])
            transfer = {**export_workspace(root), 'excluded_frames': ['science/1.fits'], 'solutions': [solved(review)]}
            variants = []
            for key, value in [('width', 64), ('wcs_sha256', '0' * 64), ('planet_name', '../not-a-planet'),
                               ('geometry_preserved', False), ('solver', 'unknown')]:
                invalid = deepcopy(transfer); invalid['solutions'][0][key] = value; variants.append(invalid)
            invalid = deepcopy(transfer); invalid['frames'][0]['observed_at'] = 'changed'; variants.append(invalid)
            invalid = deepcopy(transfer); invalid['frames'][0]['path'] = '../science/0.fits'; variants.append(invalid)
            invalid = deepcopy(transfer); invalid['frames'][1] = invalid['frames'][0]; variants.append(invalid)
            variants.extend([{**transfer, 'excluded_frames': [{}]}, {**transfer, 'solutions': [None]},
                             {**transfer, 'frames': [None] * 3}, {**transfer, 'excluded_frames': [f['path'] for f in review['frames']]}])
            for invalid in variants:
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    import_workspace(root, invalid)
                self.assertEqual(load_exclusions(root, review, review_revision(review)), ['science/2.fits'])
                self.assertEqual(list(root.glob('plate-solve-*')), [])

    def test_handoff_routes_reject_active_operations_and_restore_failed_review(self):
        from fastapi.testclient import TestClient
        from app.models import ReductionStatus, JobState
        from app.store import JobStore
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            'EXORELAY_WORK_ROOT': temporary + '/work', 'EXORELAY_DATA_ROOT': temporary + '/data',
            'EXORELAY_WORKER_TOKEN': 'handoff-token',
        }):
            from app import main
            store = JobStore(); job_id = str(uuid4()); root = store.path.parent / job_id
            review = review_at(root)
            store.create(ReductionStatus(job_id=job_id, state=JobState.FAILED, progress=50, message='Failed', error='Stopped'))
            transfer = {**export_workspace(root), 'solutions': [solved(review)], 'excluded_frames': ['science/1.fits']}
            with patch.object(main, 'store', store):
                client = TestClient(main.app); path = f'/jobs/{job_id}/workspace'; headers = {'Authorization': 'Bearer handoff-token'}
                self.assertEqual(client.get(path).status_code, 401)
                with patch.dict(main.plate_solver.tasks, {root / 'plate-solve-ongoing.json': None}):
                    self.assertTrue(client.get(path, headers=headers).json()['busy'])
                    self.assertEqual(client.post(path, headers=headers, json={'workspace': transfer}).status_code, 409)
                preparation = {root / 'frame-preparation.json': object()}
                with patch.object(main.frame_preparation, 'tasks', preparation):
                    self.assertTrue(main.workspace_busy(job_id), 'Input expiry must still protect preparation')
                    exported = client.get(path, headers=headers)
                    self.assertEqual(exported.status_code, 200)
                    self.assertFalse(exported.json()['busy'])
                    self.assertIsNotNone(exported.json()['workspace'])
                    response = client.post(path, headers=headers, json={'workspace': transfer})
                    self.assertEqual(main.frame_preparation.tasks, preparation)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(store.get(job_id).state, JobState.READY)
                self.assertIsNone(store.get(job_id).error)
                self.assertEqual(load_exclusions(root, review, review_revision(review)), ['science/1.fits'])
                self.assertEqual(len(list(root.glob('plate-solve-*.fits'))), 1)

    def test_browser_only_source_queues_inspection_under_existing_id_and_stages_its_wcs(self):
        from fastapi.testclient import TestClient
        from app.store import JobStore
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            'EXORELAY_WORK_ROOT': temporary + '/work', 'EXORELAY_DATA_ROOT': temporary + '/data',
            'EXORELAY_WORKER_TOKEN': 'handoff-token',
        }):
            from app import main
            store = JobStore(); job_id = str(uuid4()); root = store.path.parent / job_id
            source = Path(temporary) / 'data' / job_id; source.mkdir(parents=True)
            (source / 'input.zip').write_bytes(b'verified original input')
            with patch.object(main, 'store', store), patch.object(main, 'submit_job') as submit:
                client = TestClient(main.app); path = f'/jobs/{job_id}/workspace'; headers = {'Authorization': 'Bearer handoff-token'}
                exported = client.get(path, headers=headers).json()
                self.assertTrue(exported['source_available']); self.assertIsNone(exported['workspace'])
                payload = {'version': 1, 'frames': [], 'solutions': []}
                response = client.post(path, headers=headers, json={'workspace': payload, 'observer_code': 'TEST'})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['status']['job_id'], job_id)
                self.assertEqual(response.json()['status']['state'], 'queued')
                self.assertEqual(submit.call_args.args[0], job_id)
                self.assertTrue(submit.call_args.args[2].inspect_only)
                self.assertEqual(json.loads((root / 'execution-handoff.json').read_text()), payload)
                self.assertEqual((source / 'input.zip').read_bytes(), b'verified original input')
                # Inspection must install the transferred review before advertising Ready.
                review = review_at(root)
                portable = {**export_workspace(root), 'solutions': [solved(review)], 'excluded_frames': ['science/1.fits']}
                write_json(root / 'execution-handoff.json', portable)
                metadata = SimpleNamespace(target='WASP-12 b', telescope='Test', observed_at='2026-10-21', frame_count=3)
                with patch.object(main, 'inspect_observation', return_value=metadata):
                    main._inspect_job(submit.call_args.args[2], Event())
                self.assertEqual(store.get(job_id).state.value, 'ready')
                self.assertEqual(load_exclusions(root, review, review_revision(review)), ['science/1.fits'])
                self.assertEqual(len(list(root.glob('plate-solve-*.fits'))), 1)
                self.assertFalse((root / 'execution-handoff.json').exists())
