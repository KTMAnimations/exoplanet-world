"""Distributed search claims, durable publication and helper reconnection contracts."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock
from uuid import uuid4
import zipfile

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.discovery import ledger, remote, remote_bundle, survey
from app.discovery.api import router
from app.discovery.archive import atomic_json, preserve_catalog
from app.discovery.cadence import write_curve, read_curve
from app.discovery.manager import DiscoveryManager, SHARED_OWNER
from app.discovery.remote_api import Poll


class RemoteDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(self.base / 'server')})
        self.env.start()
        self.owner, self.device = str(uuid4()), str(uuid4())
        self.manager = DiscoveryManager()
        self.manager._legacy_reused = True
        survey.control(self.manager, self.owner, 'start')
        self.protocol = remote_bundle.protocol()
        app = FastAPI()
        app.include_router(router(self.manager, lambda: None))
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.env.stop()
        self.temp.cleanup()

    def job(self, **extra):
        return self.manager.create(SHARED_OWNER, {'targets': ['123'], 'sectors': [1], 'source': 'auto',
            'period_min': .5, 'period_max': 15, 'trend_days': 2, 'mask_known': False, 'shared': True, 'survey': True, **extra})

    def poll(self, device=None, **extra):
        return remote.poll(self.manager, self.owner, device or self.device,
                           Poll(protocol=self.protocol, platform='linux', name='Test computer', **extra))

    def claim(self):
        self.job()
        remote.control(self.owner, self.device, True)
        return self.poll()['assignment']

    def package(self, assignment, eligible=False):
        directory = self.base / 'client-job'
        directory.mkdir(exist_ok=True)
        job = assignment['job']
        with patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(self.base / 'client')}):
            snapshot = preserve_catalog({'status': 'checked', 'rows': [], 'url': 'https://example.org/catalog'})
            candidates = [{'rank': 1, 'period_days': 3.1, 'depth_ppm': 1000., 'transits': 3,
                           'matches': [], 'vetting': {'status': 'clear', 'checks': []}}] if eligible else []
            result = {'tic': '123', 'candidates': candidates, 'known': {'checks': [snapshot], 'signals': []},
                      'options': {k: job[k] for k in ('period_min', 'period_max', 'trend_days', 'mask_known', 'source', 'sectors')},
                      'software': self.protocol['software'], 'followup': {'status': 'pending'}}
            write_curve(directory, '123', ['time', 'flux', 'flux_err'], [[1., 1., .01], [2., .99, .01]])
            atomic_json(directory / 'result-123.json', result)
            atomic_json(directory / 'outcome.json', {'state': 'complete', 'errors': {}})
            archive = self.base / 'result.zip'
            checksum = remote_bundle.export_bundle(directory, archive, assignment)
        return archive, checksum

    def accept(self, assignment, archive, checksum, **extra):
        return remote.accept(self.manager, extra.get('owner', self.owner), extra.get('device', self.device),
                             assignment['job']['id'], assignment['attempt'], archive, checksum)

    def test_opt_in_protocol_and_exclusive_claims(self):
        first = self.job()
        self.assertIsNone(self.poll()['assignment'])
        remote.control(self.owner, self.device, True)
        wrong = Poll(protocol={'schema': 2}, platform='darwin', name='Old helper')
        self.assertIsNone(remote.poll(self.manager, self.owner, self.device, wrong)['assignment'])
        assigned = self.poll()['assignment']
        self.assertEqual(assigned['job']['id'], first['id'])
        other = str(uuid4())
        remote.control(self.owner, other, True)
        self.assertIsNone(self.poll(other)['assignment'])
        self.assertIsNone(ledger.claim('server'))
        self.assertEqual(self.poll()['assignment']['attempt'], assigned['attempt'], 'Lost claim response recovers the same assignment')

    def test_only_initial_shared_searches_are_assignable(self):
        private = self.manager.create(self.owner, {'targets': ['123'], 'sectors': [1]})
        followup = self.job(operation='followup', parent_job=str(uuid4()))
        investigation = self.job(operation='investigate', investigation_id=str(uuid4()))
        remote.control(self.owner, self.device, True)
        self.assertIsNone(self.poll()['assignment'])
        self.assertEqual({r['id'] for r in ledger.jobs(state={'queued'})}, {private['id'], followup['id'], investigation['id']})

    def test_only_enabled_empty_queue_uses_fast_retry(self):
        self.assertEqual(self.poll()['poll_seconds'], 10)
        remote.control(self.owner, self.device, True)
        self.assertEqual(self.poll()['poll_seconds'], 2)
        self.assertEqual(self.poll(busy=True)['poll_seconds'], 10)
        survey.control(self.manager, self.owner, 'pause')
        self.assertEqual(self.poll()['poll_seconds'], 10)
        survey.control(self.manager, self.owner, 'start')
        self.job()
        self.assertEqual(self.poll()['poll_seconds'], 10)

    def test_device_pause_drains_global_pause_and_busy_suspend(self):
        assigned = self.claim()
        remote.control(self.owner, self.device, False)
        self.assertTrue(self.poll()['run'])
        self.assertEqual(remote.status(self.owner)[0]['state'], 'pausing')
        survey.control(self.manager, self.owner, 'pause')
        self.assertFalse(self.poll()['run'])
        self.assertEqual(self.manager.read(SHARED_OWNER, assigned['job']['id'])['state'], 'paused')
        survey.control(self.manager, self.owner, 'start')
        self.assertFalse(self.poll(busy=True)['run'])
        self.assertTrue(self.poll()['run'])

    def test_restart_keeps_active_lease_and_expiry_fences_old_attempt(self):
        assigned = self.claim()
        ledger.reconcile()
        job = self.manager.read(SHARED_OWNER, assigned['job']['id'])
        self.assertTrue(remote.restore(self.manager, job))
        self.assertEqual(self.poll()['assignment']['attempt'], assigned['attempt'])
        self.assertGreater(ledger.reserved_bytes(), 0)
        job = self.manager.read(SHARED_OWNER, assigned['job']['id'])
        job['remote_execution']['expires_at'] = time.time()-1
        atomic_json(self.manager.directory(SHARED_OWNER, job['id']) / 'job.json', job)
        remote.maintain(self.manager)
        second = self.poll()['assignment']
        self.assertNotEqual(second['attempt'], assigned['attempt'])
        archive, checksum = self.package(assigned)
        with self.assertRaises(HTTPException) as rejected: self.accept(assigned, archive, checksum)
        self.assertEqual(rejected.exception.status_code, 409)

    def test_import_preserves_evidence_queues_followup_and_is_idempotent(self):
        assigned = self.claim()
        archive, checksum = self.package(assigned, eligible=True)
        self.assertTrue(self.accept(assigned, archive, checksum)['accepted'])
        final = self.manager.status(self.owner, assigned['job']['id'])
        self.assertEqual(final['state'], 'complete')
        self.assertEqual(final['execution']['kind'], 'local')
        self.assertNotIn('name', final['execution'])
        self.assertNotIn('remote_receipt', final)
        self.assertNotIn('remote_execution', final)
        self.assertEqual(len(ledger.jobs(operation='followup')), 1)
        self.assertTrue(self.accept(assigned, archive, checksum)['accepted'])
        self.assertEqual(len(ledger.jobs(operation='followup')), 1)
        directory = self.manager.directory(SHARED_OWNER, assigned['job']['id'])
        self.assertEqual(read_curve(directory, '123')['flux'].tolist(), [1., .99])
        from app.discovery.evidence import bundle_files, catalog_files
        self.assertGreater(len(bundle_files(directory)), 10)
        self.assertTrue(catalog_files(final['results']))
        survey.control(self.manager, self.owner, 'pause')
        survey.advance(self.manager)
        entry = survey.entries(self.owner)[0]
        self.assertEqual(entry['job_id'], assigned['job']['id'])
        self.assertEqual(entry['signals'][0]['period_days'], 3.1)

    def test_owner_device_and_digest_cannot_overwrite_receipt(self):
        assigned = self.claim()
        archive, checksum = self.package(assigned)
        for fields in ({'owner': str(uuid4())}, {'device': str(uuid4())}):
            with self.assertRaises(HTTPException): self.accept(assigned, archive, checksum, **fields)
        self.accept(assigned, archive, checksum)
        with self.assertRaises(HTTPException): self.accept(assigned, archive, 'f'*64)

    def test_interrupted_publication_replays_before_reassignment(self):
        assigned = self.claim()
        archive, checksum = self.package(assigned)
        with patch.object(remote_bundle, 'publish_files', side_effect=OSError('Interrupted disk write')):
            with self.assertRaises(OSError): self.accept(assigned, archive, checksum)
        directory = self.manager.directory(SHARED_OWNER, assigned['job']['id'])
        self.assertTrue((directory / '.remote-publication.json').exists())
        ledger.reconcile()
        self.assertTrue(remote.restore(self.manager, self.manager.read(SHARED_OWNER, assigned['job']['id'])))
        self.assertEqual(self.manager.read(SHARED_OWNER, assigned['job']['id'])['state'], 'complete')
        self.assertFalse((directory / '.remote-publication.json').exists())
        self.assertTrue(self.accept(assigned, archive, checksum)['accepted'])

    def test_unlisted_paths_corruption_and_source_code_are_rejected(self):
        assigned = self.claim()
        for name in ('../escape.json', 'source/app/discovery/science.py', 'curve-999.npz'):
            archive, checksum = self.package(assigned)
            with zipfile.ZipFile(archive, 'a') as bundle: bundle.writestr(name, 'untrusted')
            with self.assertRaises(ValueError): self.accept(assigned, archive, checksum)
        archive, checksum = self.package(assigned)
        with zipfile.ZipFile(archive) as bundle:
            contents = {p.filename: bundle.read(p.filename) for p in bundle.infolist()}
        contents['curve-123.npz'] = b'corrupt'
        with zipfile.ZipFile(archive, 'w') as bundle:
            for name, content in contents.items(): bundle.writestr(name, content)
        with self.assertRaises(ValueError): self.accept(assigned, archive, checksum)

    def test_http_upload_hash_and_retry(self):
        assigned = self.claim()
        archive, checksum = self.package(assigned)
        url = f"/discovery/{self.owner}/computers/{self.device}/results/{assigned['job']['id']}"
        headers = {'Content-Type': 'application/zip', 'x-local-attempt': assigned['attempt'], 'x-content-sha256': 'f'*64}
        self.assertEqual(self.client.post(url, content=archive.read_bytes(), headers=headers).status_code, 422)
        headers['x-content-sha256'] = checksum
        self.assertEqual(self.client.post(url, content=archive.read_bytes(), headers=headers).status_code, 200)
        self.assertEqual(self.client.post(url, content=archive.read_bytes(), headers=headers).status_code, 200)

    def test_actual_scientific_search_round_trips_without_changing_measurements(self):
        import numpy as np
        from app.discovery.process import main
        assigned = self.claim()
        job = assigned['job']
        directory = self.base / 'computed-job'; directory.mkdir()
        atomic_json(directory / 'job.json', job)
        times = np.arange(0, 18, .02)
        flux = 1 + np.random.default_rng(42).normal(0, .0005, len(times))
        flux[np.abs((times - .6 + 1.6) % 3.2 - 1.6) < .06] -= .006
        curve = {'time': times, 'raw': flux.copy(), 'flux': flux, 'error': np.full(len(times), .0005),
                 'sector': np.ones(len(times)), 'metadata': {'sector': 1, 'input_cadences': len(times), 'retained_cadences': len(times)}}
        product = {'target_name': '123', 'sequence_number': 1, 'provenance_name': 'SPOC', 'dataURL': 'mast:TESS/product/fixture_lc.fits'}
        known = {'signals': [], 'checks': []}
        # Only archive transport is replaced. BLS, detrending, LEO vetting,
        # numerical serialization and server publication execute normally.
        with patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(self.base / 'client')}), \
             patch('app.discovery.process.select_products', return_value=[product]), \
             patch('app.discovery.process.host_products', return_value=[product]), \
             patch('app.discovery.process.prefetch_products', return_value=[self.base / 'fixture.fits']), \
             patch('app.discovery.process.star_details', return_value={}), \
             patch('app.discovery.process.known_signals', return_value=known), \
             patch('app.discovery.process.tce_signals', return_value=([], {'source': 'TCE', 'status': 'checked'})), \
             patch('app.discovery.science.load_curve', return_value=curve):
            main(directory)
            original = json.loads((directory / 'result-123.json').read_text())
            self.assertTrue(any(abs(c['period_days']-3.2) < .02 for c in original['candidates']))
            archive = self.base / 'science.zip'
            checksum = remote_bundle.export_bundle(directory, archive, assigned)
        self.accept(assigned, archive, checksum)
        imported = self.manager.status(self.owner, job['id'])['results'][0]
        self.assertEqual(imported['candidates'], original['candidates'])
        self.assertEqual(imported['software'], original['software'])


class HelperDiscoveryTests(unittest.TestCase):
    def test_global_pause_does_not_resume_during_the_next_network_request(self):
        from local_runner.discovery import DiscoveryClient
        from local_runner.cloud import CloudConnection
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            runtime = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(base / 'work')})
            runtime.start(); self.addCleanup(runtime.stop)
            cloud = CloudConnection(base / 'private', 'https://example.test', 8765)
            cloud.connection = {'id': str(uuid4()), 'user': {'id': str(uuid4())}}
            client = DiscoveryClient(cloud, base)
            assignment = {'job': {'id': str(uuid4())}, 'attempt': str(uuid4())}
            client.saved = {'assignment': assignment, 'device': cloud.connection['id'], 'owner': cloud.user['id'], 'server': cloud.server}
            client.directory().mkdir(parents=True)
            client.process = Mock(); client.process.poll.return_value = None
            client.paused = True
            def poll(*args, **kwargs):
                self.assertTrue(client.paused)
                return {'enabled': True, 'assignment': assignment, 'run': False}
            with patch.object(cloud, 'request', side_effect=poll), \
                    patch('local_runner.discovery.discovery_resources.process_rss_bytes', return_value=None), \
                    patch.object(client, 'suspend', wraps=client.suspend) as suspend:
                client.tick()
                self.assertNotIn(unittest.mock.call(False), suspend.call_args_list)

    def test_restarted_interrupted_helper_abandons_without_reexecuting(self):
        from local_runner.discovery import DiscoveryClient
        from local_runner.cloud import CloudConnection, write_json
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            runtime = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(base / 'work')})
            runtime.start(); self.addCleanup(runtime.stop)
            cloud = CloudConnection(base / 'private', 'https://example.test', 8765)
            cloud.connection = {'id': str(uuid4()), 'user': {'id': str(uuid4())}}
            client = DiscoveryClient(cloud, base)
            assignment = {'job': {'id': str(uuid4())}, 'attempt': str(uuid4())}
            client.saved = {'assignment': assignment, 'device': cloud.connection['id'], 'owner': cloud.user['id'], 'server': cloud.server}
            with patch.object(cloud, 'request', return_value={'enabled': True, 'assignment': None}) as request:
                client.tick()
            self.assertTrue(request.call_args.kwargs['json']['abandon'])
            self.assertFalse(client.saved)
            self.assertIsNone(client.process)

    def test_connection_change_preserves_files_and_clears_old_work(self):
        from local_runner.discovery import DiscoveryClient
        from local_runner.cloud import CloudConnection
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            runtime = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(base / 'work')})
            runtime.start(); self.addCleanup(runtime.stop)
            cloud = CloudConnection(base / 'private', 'https://example.test', 8765)
            cloud.connection = {'id': str(uuid4()), 'user': {'id': str(uuid4())}}
            client = DiscoveryClient(cloud, base)
            client.saved = {'assignment': {'job': {'id': str(uuid4())}, 'attempt': str(uuid4())},
                            'device': 'previous-device', 'owner': cloud.user['id'], 'server': cloud.server}
            directory = client.directory(); directory.mkdir(parents=True)
            (directory / 'retained.json').write_text('{}')
            with patch.object(cloud, 'request', return_value={'enabled': False, 'assignment': None}) as request:
                client.tick()
            self.assertIsNone(request.call_args.kwargs['json']['job'])
            self.assertTrue((directory / 'retained.json').exists())


if __name__ == '__main__': unittest.main()
