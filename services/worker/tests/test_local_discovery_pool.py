import json
import io
import os
from pathlib import Path
from queue import Queue
import signal
import sys
import tempfile
from threading import Event, Lock, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from local_runner.discovery import CatalogAcknowledgements, DiscoveryClient, DiscoveryPool
from local_runner.cloud import CloudError, write_json
from local_runner import discovery_resources
from app.discovery import ledger
from app.discovery.archive import atomic_json
from app.discovery.remote_bundle import protocol


class LocalDiscoveryPoolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(self.root / 'work'),
                                      'MPLBACKEND': 'Agg'})
        env.start(); self.addCleanup(env.stop)
        memory = patch.object(discovery_resources, 'available_memory_bytes', return_value=16 * 1024**3)
        memory.start(); self.addCleanup(memory.stop)
        self.cloud = SimpleNamespace(user={'id': str(uuid4())}, connection={'id': str(uuid4())},
                                     server='https://example.test', request=Mock())

    def assignment(self):
        job = {'id': str(uuid4()), 'owner': ledger.SHARED_OWNER, 'shared': True, 'survey': True,
               'state': 'running', 'targets': [], 'sectors': [1], 'source': 'auto', 'period_min': .5,
               'period_max': 15., 'trend_days': 2., 'mask_known': False, 'request_key': 'a' * 64,
               'created_at': time.time()}
        return {'job': job, 'attempt': str(uuid4()), 'expires_at': time.time() + 180, 'protocol': protocol()}

    def saved(self, client, assignment):
        client.saved = {'assignment': assignment, 'device': self.cloud.connection['id'],
                        'owner': self.cloud.user['id'], 'server': self.cloud.server}
        client.directory().mkdir(parents=True)
        atomic_json(client.directory() / 'job.json', assignment['job'])
        write_json(client.path, client.saved)

    def wait_complete(self, client):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if client.collect_completion(): return
            time.sleep(.05)
        self.fail('Numerical child did not finish its empty, offline job')

    def test_real_persistent_child_reuses_pid_and_releases_each_reservation(self):
        assignments = [self.assignment(), self.assignment()]
        current, uploads = None, []
        def request(method, path, **kwargs):
            nonlocal current
            if path.endswith('/poll'):
                if current is None and assignments: current = assignments.pop(0)
                return {'enabled': True, 'run': True, 'assignment': current}
            uploads.append(kwargs['content'].read())
            current = None
            return {'accepted': True}
        self.cloud.request.side_effect = request
        client = DiscoveryClient(self.cloud, self.root)
        self.addCleanup(client.stop)
        client.tick(); pid = client.process.pid
        first_directory = client.directory()
        self.assertGreater(ledger.reserved_bytes(), 0)
        self.wait_complete(client)
        self.assertTrue(client.tick(), 'A synced result requests immediate refill')
        self.assertEqual(ledger.reserved_bytes(), 0)
        self.assertEqual(client.process.pid, pid)
        self.assertFalse(client.public_state()['running'])
        client.tick()
        self.assertEqual(client.process.pid, pid)
        self.wait_complete(client)
        self.assertTrue(client.tick())
        self.assertEqual(client.synced_count, 2)
        self.assertEqual(len(uploads), 2)
        self.assertEqual(ledger.reserved_bytes(), 0)
        self.assertFalse(first_directory.exists())
        self.assertEqual(ledger.evidence_bytes(), 0)

    def test_slots_have_independent_state_and_can_poll_during_sibling_upload(self):
        first = DiscoveryClient(self.cloud, self.root, slot=0, slots=2)
        second = DiscoveryClient(self.cloud, self.root, slot=1, slots=2)
        assignment = self.assignment(); self.saved(first, assignment)
        atomic_json(first.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        uploading, release = Event(), Event()
        seen = []
        def request(method, path, **kwargs):
            if path.endswith('/poll'):
                payload = kwargs['json']; seen.append((payload['slot'], payload['slots']))
                return {'enabled': True, 'run': True, 'assignment': assignment if payload['slot'] == 0 else None}
            uploading.set(); release.wait(5)
            return {'accepted': True}
        self.cloud.request.side_effect = request
        thread = Thread(target=first.tick)
        thread.start()
        try:
            self.assertTrue(uploading.wait(5))
            second.tick()
            self.assertIn((1, 2), seen)
            self.assertEqual(first.path.name, 'discovery.json')
            self.assertEqual(second.path.name, 'discovery-1.json')
            self.assertTrue(first.saved)
            self.assertFalse(second.saved)
        finally:
            release.set(); thread.join(5)
            first.stop(); second.stop()

    def test_server_retry_hint_is_bounded_and_resets_on_failed_poll(self):
        client = DiscoveryClient(self.cloud, self.root)
        for delay, expected in ((2, 2), (10, 10), (0, 10), (True, 10), (None, 10), (1000, 10)):
            self.cloud.request.return_value = {'enabled': True, 'assignment': None, 'poll_seconds': delay}
            client.tick()
            self.assertEqual(client.poll_seconds, expected)
        client.poll_seconds = 2
        self.cloud.request.side_effect = CloudError('Temporarily offline')
        with self.assertRaises(CloudError): client.tick()
        self.assertEqual(client.poll_seconds, 10)

    def test_idle_paused_warm_child_resumes_next_assignment_with_same_pid(self):
        client = DiscoveryClient(self.cloud, self.root)
        self.addCleanup(client.stop)
        first, second = self.assignment(), self.assignment()
        first_response = {'enabled': True, 'run': True, 'assignment': first}
        self.cloud.request.return_value = first_response
        client.tick()
        pid = client.process.pid
        self.wait_complete(client)
        self.cloud.request.side_effect = [first_response, {'accepted': True}]
        self.assertTrue(client.tick())
        self.assertFalse(client.saved)
        client.suspend(True)  # A retryable idle poll failure pauses the warm child.
        self.assertTrue(client.paused)

        second_response = {'enabled': True, 'run': True, 'assignment': second}
        self.cloud.request.side_effect = None
        self.cloud.request.return_value = second_response
        client.tick()
        self.assertEqual(client.process.pid, pid)
        self.assertFalse(client.paused)
        self.wait_complete(client)
        self.cloud.request.side_effect = [second_response, {'accepted': True}]
        self.assertTrue(client.tick())
        self.assertEqual(client.synced_count, 2)
        self.assertEqual(client.process.pid, pid)
        self.assertEqual(ledger.reserved_bytes(), 0)

    def test_low_memory_blocks_new_claim_but_does_not_suspend_existing_job(self):
        client = DiscoveryClient(self.cloud, self.root)
        self.cloud.request.return_value = {'enabled': True, 'assignment': None, 'run': False}
        with patch.object(discovery_resources, 'available_memory_bytes', return_value=2 * 1024**3):
            client.tick()
        self.assertTrue(self.cloud.request.call_args.kwargs['json']['busy'])
        self.assertEqual(client.message, 'Waiting for available memory')
        assignment = self.assignment(); self.saved(client, assignment)
        client.process = Mock(pid=123); client.process.poll.return_value = None
        self.cloud.request.return_value = {'enabled': True, 'assignment': assignment, 'run': True}
        with patch.object(discovery_resources, 'available_memory_bytes', return_value=0), \
                patch.object(discovery_resources, 'process_rss_bytes', return_value=200 * 1024**2), \
                patch.object(client, 'suspend') as suspend:
            client.tick()
        self.assertFalse(self.cloud.request.call_args.kwargs['json']['busy'])
        suspend.assert_called_once_with(False)
        client.process = None

    def test_observation_pause_uses_ledger_barrier_and_memory_overrun_abandons(self):
        client = DiscoveryClient(self.cloud, self.root, busy=lambda: True)
        assignment = self.assignment(); self.saved(client, assignment)
        process = Mock(pid=123); process.poll.return_value = None
        client.process = process
        self.cloud.request.return_value = {'enabled': True, 'assignment': assignment, 'run': False}
        with patch.object(discovery_resources, 'process_rss_bytes', return_value=200 * 1024**2), \
                patch('local_runner.discovery.os.killpg') as kill, patch.object(ledger, 'writer_barrier', wraps=ledger.writer_barrier) as barrier:
            client.tick()
        self.assertTrue(client.paused)
        barrier.assert_called_once()
        kill.assert_called_once_with(123, signal.SIGSTOP)
        def terminate(): client.process = None
        with patch.object(discovery_resources, 'process_rss_bytes', return_value=4 * 1024**3), \
                patch.object(client, 'terminate', side_effect=terminate):
            client.tick()
        self.assertTrue(self.cloud.request.call_args.kwargs['json']['abandon'])

    def test_restart_releases_orphan_reservation_and_preserves_evidence(self):
        pool = DiscoveryPool(self.cloud, self.root, workers=2)
        assignment = self.assignment(); self.saved(pool.clients[0], assignment)
        retained = pool.clients[0].directory() / 'retained.json'; retained.write_text('{}')
        ledger.reserve(assignment['job']['id'], 1024, 2 * 1024**3)
        with patch.object(DiscoveryClient, 'start'):
            self.assertTrue(pool.start())
        self.addCleanup(pool.stop)
        self.assertEqual(ledger.reserved_bytes(), 0)
        self.assertTrue(retained.exists())
        self.assertGreater(ledger.evidence_bytes(), 0)
        self.cloud.request.return_value = {'enabled': True, 'assignment': None, 'run': False}
        pool.clients[0].tick()
        self.assertTrue(self.cloud.request.call_args.kwargs['json']['abandon'])

    def test_only_one_pool_owns_a_data_folder(self):
        first, second = (DiscoveryPool(self.cloud, self.root, workers=2) for _ in range(2))
        with patch.object(DiscoveryClient, 'start'):
            self.assertTrue(first.start())
            self.assertFalse(second.start())
            self.assertIn('already running', second.public_state()['error'])
            first.stop()
            self.assertTrue(second.start())
        second.stop()

    def test_unsupported_platform_keeps_observation_helper_startup_available(self):
        pool = DiscoveryPool(self.cloud, self.root, workers=2)
        with patch('local_runner.discovery.sys.platform', 'win32'), patch.object(DiscoveryClient, 'start') as start:
            self.assertFalse(pool.start())
        start.assert_not_called()
        self.assertIsNone(pool._file)
        self.assertIn('macOS and Linux', pool.public_state()['error'])

    def test_completed_child_without_outcome_is_abandoned(self):
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        client._worker = Mock()
        client._worker.process.poll.return_value = None
        client._worker.responses = Queue()
        client._worker.responses.put({'job': assignment['job']['id'], 'rss_bytes': 100})
        def close(): client._worker.process = None
        client._worker.close.side_effect = close
        self.cloud.request.return_value = {'enabled': True, 'run': False, 'assignment': None}
        client.tick()
        self.assertTrue(self.cloud.request.call_args.kwargs['json']['abandon'])
        self.assertFalse(client.saved)

    def test_full_quota_abandons_interrupted_work_but_uploads_completed_evidence(self):
        from app.discovery.limits import CapacityError
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        self.cloud.request.return_value = {'enabled': True, 'run': False, 'assignment': None}
        with patch('app.discovery.limits.check_capacity', side_effect=CapacityError('Storage limit reached')):
            client.tick()
        self.assertTrue(self.cloud.request.call_args.kwargs['json']['abandon'])
        self.assertFalse(client.saved)
        assignment = self.assignment(); self.saved(client, assignment)
        atomic_json(client.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        self.cloud.request.side_effect = [{'enabled': True, 'run': True, 'assignment': assignment}, {'accepted': True}]
        with patch('app.discovery.limits.check_capacity', side_effect=CapacityError('Storage limit reached')):
            self.assertTrue(client.tick())
        self.assertFalse(self.cloud.request.call_args_list[-2].kwargs['json']['abandon'])
        self.assertFalse(client.saved)

    def test_full_quota_prevents_further_claims_and_reports_retention(self):
        from app.discovery.limits import CapacityError
        client = DiscoveryClient(self.cloud, self.root)
        self.cloud.request.return_value = {'enabled': True, 'run': False, 'assignment': None}
        with patch('app.discovery.limits.check_capacity', side_effect=CapacityError('Discovery storage limit reached.')):
            client.tick()
        self.assertTrue(self.cloud.request.call_args.kwargs['json']['busy'])
        self.assertEqual(client.error, 'Discovery storage limit reached.')

    def test_idle_warm_process_releases_memory_when_admission_is_blocked(self):
        client = DiscoveryClient(self.cloud, self.root)
        self.cloud.request.return_value = {'enabled': True, 'run': False, 'assignment': None}
        with patch.object(discovery_resources, 'available_memory_bytes', return_value=2 * 1024**3), \
                patch.object(client, 'terminate') as terminate:
            client.tick()
        terminate.assert_called_once()

    def test_retryable_network_failure_suspends_without_losing_assignment(self):
        client = DiscoveryClient(self.cloud, self.root)
        self.saved(client, self.assignment())
        def stop_wait(seconds):
            client.stop_event.set()
            return True
        with patch.object(client, 'tick', side_effect=CloudError('temporarily offline')), \
                patch.object(client, 'suspend') as suspend, patch.object(client, 'clear') as clear, \
                patch.object(client, 'terminate') as terminate, patch.object(client.stop_event, 'wait', side_effect=stop_wait):
            client.run()
        suspend.assert_called_once_with(True)
        clear.assert_not_called()
        terminate.assert_called_once()  # Explicit loop shutdown still stops compute.
        self.assertTrue(client.saved)

    def test_reduced_concurrency_drains_old_slots_without_claiming_new_work(self):
        old = DiscoveryClient(self.cloud, self.root, slot=3, slots=4)
        assignment = self.assignment(); self.saved(old, assignment)
        evidence = old.directory() / 'retained.json'; evidence.write_text('{}')
        ledger.reserve(assignment['job']['id'], 1024, 2 * 1024**3)
        pool = DiscoveryPool(self.cloud, self.root, workers=2)
        with patch.object(DiscoveryClient, 'start'):
            pool.start()
        self.addCleanup(pool.stop)
        self.assertEqual(ledger.reserved_bytes(), 0)
        self.assertEqual(len(pool.retired), 1)
        self.cloud.request.return_value = {'enabled': True, 'run': False, 'assignment': None}
        retired = pool.retired[0]
        retired.tick()
        payload = self.cloud.request.call_args.kwargs['json']
        self.assertEqual((payload['slot'], payload['slots']), (3, 4))
        self.assertTrue(payload['abandon'])
        self.assertTrue(payload['busy'])
        self.assertFalse(retired.saved)
        self.cloud.request.reset_mock()
        retired.run()
        self.cloud.request.assert_not_called()
        self.assertTrue(evidence.exists())

    def test_stop_signals_siblings_before_waiting_and_preserves_lock_for_pending_upload(self):
        pool = DiscoveryPool(self.cloud, self.root, workers=2)
        with patch.object(DiscoveryClient, 'start'):
            pool.start()
        release = Event()
        pending = Thread(target=lambda: release.wait(5)); pending.start()
        pool.clients[0].thread = pending
        calls = []
        def stop():
            calls.append(all(client.stop_event.is_set() for client in pool.clients))
        with patch.object(DiscoveryClient, 'stop', side_effect=stop):
            pool.stop()
        self.assertEqual(calls, [True, True])
        self.assertIsNotNone(pool._file)
        release.set(); pending.join()
        for _ in range(100):
            if pool._file is None: break
            time.sleep(.01)
        self.assertIsNone(pool._file)

    def test_recycle_and_aggregated_session_counts(self):
        pool = DiscoveryPool(self.cloud, self.root, workers=2)
        first, second = pool.clients
        assignment = self.assignment(); self.saved(first, assignment)
        atomic_json(first.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        first._worker = Mock(completed=15)
        first._worker.process.poll.return_value = None
        first.completed = True
        first.completion = {'rss_bytes': 200 * 1024**2}
        self.cloud.request.side_effect = [{'enabled': True, 'run': True, 'assignment': assignment}, {'accepted': True}]
        with patch.object(first, 'suspend'):
            self.assertTrue(first.tick())
        first._worker.close.assert_called_once()
        second.synced_count = 4
        state = pool.public_state()
        self.assertEqual((state['worker_count'], state['synced_count']), (2, 5))
        self.assertEqual(len(state['workers']), 2)

    def test_network_error_kills_compute_and_retries_completed_package_without_reexport(self):
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        atomic_json(client.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        (client.directory() / 'results.zip').write_bytes(b'cached exact package')
        self.cloud.request.side_effect = [{'enabled': True, 'run': True, 'assignment': assignment}, CloudError('offline')]
        with patch('app.discovery.remote_bundle.export_bundle') as export:
            with self.assertRaises(CloudError): client.tick()
        export.assert_not_called()
        self.assertTrue(client.saved)
        self.cloud.request.side_effect = [{'enabled': True, 'run': True, 'assignment': assignment}, {'accepted': True}]
        with patch('app.discovery.remote_bundle.export_bundle') as export:
            self.assertTrue(client.tick())
        export.assert_not_called()
        self.assertFalse(client.saved)

    def test_retained_transfer_copy_does_not_exhaust_per_job_science_budget(self):
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        atomic_json(client.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        (client.directory() / 'results.zip').write_bytes(b'x' * 100)
        self.cloud.request.side_effect = [{'enabled': True, 'run': True, 'assignment': assignment}, {'accepted': True}]
        with patch('app.discovery.limits.JOB_BYTES', 128), patch.object(ledger, 'sync_files', return_value=200):
            self.assertTrue(client.tick())
        self.assertFalse(self.cloud.request.call_args_list[0].kwargs['json']['abandon'])

    def test_unconfirmed_upload_keeps_evidence_and_assignment(self):
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        atomic_json(client.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        directory = client.directory()
        for response in ({'accepted': False}, {}, {'accepted': 1}, None):
            self.cloud.request.return_value = response
            with self.assertRaises(CloudError): client._sync_evidence(assignment)
            self.assertTrue((directory / 'results.zip').exists())
            self.assertNotIn('receipt', client.saved)
            self.assertTrue(client.saved)

    def test_accepted_cleanup_resumes_after_restart_without_upload_or_other_deletions(self):
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        atomic_json(client.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        directory = client.directory()
        sibling = DiscoveryClient(self.cloud, self.root, slot=1)
        self.saved(sibling, self.assignment())
        observation = self.root / 'work/observation/output'; observation.mkdir(parents=True)
        (observation / 'result.txt').write_text('keep')
        self.cloud.request.return_value = {'accepted': True}
        with patch('local_runner.discovery.shutil.rmtree', side_effect=OSError('temporary filesystem error')):
            with self.assertRaises(OSError): client._sync_evidence(assignment)
        self.assertIn('receipt', json.loads(client.path.read_text()))
        self.assertTrue((directory / 'results.zip').exists())
        # Simulate an interrupted deletion after the archive itself was removed.
        (directory / 'results.zip').unlink()
        restarted = DiscoveryClient(self.cloud, self.root)
        self.cloud.request.reset_mock()
        self.assertTrue(restarted.tick())
        self.cloud.request.assert_not_called()
        self.assertFalse(directory.exists())
        self.assertFalse(restarted.saved)
        self.assertEqual(restarted.synced_count, 1)
        self.assertTrue(sibling.directory().exists())
        self.assertEqual((observation / 'result.txt').read_text(), 'keep')

    def test_changed_accepted_package_is_preserved(self):
        from app.discovery.remote_bundle import digest
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        package = client.directory() / 'results.zip'; package.write_bytes(b'accepted')
        client.saved['receipt'] = {'job': assignment['job']['id'], 'attempt': assignment['attempt'], 'sha256': digest(package)}
        write_json(client.path, client.saved)
        package.write_bytes(b'different evidence')
        with self.assertRaisesRegex(ValueError, 'changed after acceptance'): client.tick()
        self.assertEqual(package.read_bytes(), b'different evidence')
        self.cloud.request.assert_not_called()

    def test_acceptance_persistence_failure_prevents_deletion_on_every_retry(self):
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        atomic_json(client.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        directory = client.directory()
        self.cloud.request.return_value = {'accepted': True}
        with patch('local_runner.discovery.write_json', side_effect=OSError('disk full')), \
                patch('local_runner.discovery.shutil.rmtree') as remove:
            with self.assertRaises(OSError): client._sync_evidence(assignment)
            with self.assertRaises(OSError): client.tick()
            remove.assert_not_called()
        self.assertTrue((directory / 'results.zip').exists())
        self.assertNotIn('receipt', json.loads(client.path.read_text()))
        self.assertTrue(client.tick())
        self.assertFalse(directory.exists())

    def test_cleanup_rejects_linked_attempt_and_mismatched_receipt(self):
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        directory = client.directory()
        client.saved['receipt'] = {'job': assignment['job']['id'], 'attempt': str(uuid4()), 'sha256': 'a'*64}
        with self.assertRaisesRegex(ValueError, 'Invalid discovery acceptance'): client.tick()
        self.assertTrue(directory.exists())
        client.saved['receipt']['attempt'] = assignment['attempt']
        elsewhere = self.root / 'important'; directory.rename(elsewhere); directory.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'Unsafe discovery cleanup'): client.tick()
        self.assertTrue((elsewhere / 'job.json').exists())

    def test_catalog_acknowledgements_are_shared_bounded_persisted_and_identity_scoped(self):
        pool = DiscoveryPool(self.cloud, self.root, workers=2)
        cache = pool.clients[0].catalogs
        self.assertIs(cache, pool.clients[1].catalogs)
        package = self.root / 'acknowledged.zip'
        for start, end in ((0, 500), (500, 1000), (1000, 1025)):
            files = {f'catalogs/raw/{number:064x}': {'size': 1, 'sha256': f'{number:064x}'} for number in range(start, end)}
            with zipfile.ZipFile(package, 'w') as archive:
                archive.writestr('manifest.json', json.dumps({'schema': 1, 'files': files}))
            cache.remember(package)
        self.assertEqual(len(cache.known()), 1024)
        self.assertNotIn('catalogs/raw/' + '0' * 64, cache.known())
        self.assertEqual(CatalogAcknowledgements(self.cloud, self.root).known(), cache.known())
        old_identity = cache.identity.copy()
        self.cloud.connection['id'] = str(uuid4())
        self.assertEqual(cache.known(), {})
        cache.remember(package, identity=old_identity)
        self.assertEqual(cache.known(), {}, 'An old upload receipt cannot populate a newly connected device')

    def test_missing_catalog_response_rebuilds_full_package_without_losing_evidence(self):
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        directory = client.directory()
        outcome = directory / 'outcome.json'
        atomic_json(outcome, {'state': 'failed', 'errors': {}})
        package = directory / 'results.zip'
        with zipfile.ZipFile(package, 'w') as archive:
            archive.writestr('manifest.json', json.dumps({'schema': 2, 'files': {}, 'reused_catalogs': []}))
        response = {'enabled': True, 'run': True, 'assignment': assignment}
        self.cloud.request.side_effect = [response, CloudError('Resend complete catalogs', 424)]
        self.assertTrue(client.tick())
        self.assertTrue(client.saved['full_catalogs'])
        self.assertFalse(package.exists())
        self.assertTrue(outcome.exists())
        self.assertEqual(client.synced_count, 0)
        uploads = []
        def accept(method, path, **kwargs):
            if path.endswith('/poll'): return response
            uploads.append(kwargs['content'].read())
            return {'accepted': True}
        self.cloud.request.side_effect = accept
        self.assertTrue(client.tick())
        with zipfile.ZipFile(io.BytesIO(uploads[0])) as archive:
            self.assertEqual(json.loads(archive.read('manifest.json'))['schema'], 1)
            self.assertIn('outcome.json', archive.namelist())
        self.assertFalse(directory.exists())
        self.assertFalse(client.saved)
        self.assertEqual(client.synced_count, 1)

    def test_four_uploads_run_at_once_and_waiter_starts_immediately_before_packaging(self):
        pool = DiscoveryPool(self.cloud, self.root, workers=5)
        assignments = [self.assignment() for _ in pool.clients]
        for client, assignment in zip(pool.clients, assignments):
            self.saved(client, assignment)
            atomic_json(client.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        started, release = [Event() for _ in range(5)], [Event() for _ in range(5)]
        fifth_polled = Event()
        lock, active, maximum, errors = Lock(), 0, 0, []
        def request(method, path, **kwargs):
            nonlocal active, maximum
            if path.endswith('/poll'):
                slot = kwargs['json']['slot']
                if slot == 4: fifth_polled.set()
                return {'enabled': True, 'run': False, 'assignment': assignments[slot]}
            slot = next(i for i, assignment in enumerate(assignments) if assignment['job']['id'] in path)
            with lock:
                active += 1
                maximum = max(maximum, active)
            started[slot].set()
            try:
                if not release[slot].wait(5):
                    raise AssertionError('Upload fixture did not release')
                return {'accepted': True}
            finally:
                with lock: active -= 1
        self.cloud.request.side_effect = request
        def tick(client):
            try: client.tick()
            except BaseException as error: errors.append(error)
        threads = [Thread(target=tick, args=(client,)) for client in pool.clients]
        queued_directory = pool.clients[4].directory()
        try:
            for thread in threads[:4]: thread.start()
            self.assertTrue(all(event.wait(3) for event in started[:4]))
            threads[4].start()
            self.assertTrue(fifth_polled.wait(3))
            self.assertFalse(started[4].is_set())
            self.assertFalse((queued_directory / 'results.zip').exists())
            release[0].set()
            self.assertTrue(started[4].wait(1), 'Queued upload waited for the ten-second retry timer')
            self.assertEqual(maximum, 4)
        finally:
            for event in release: event.set()
            for thread in threads:
                if thread.ident: thread.join(5)
            for client in pool.clients: client.stop()
        self.assertEqual(errors, [])
        self.assertEqual(pool.public_state()['synced_count'], 5)

    def test_waiting_upload_renews_heartbeat_at_ten_seconds_without_fast_polling(self):
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        atomic_json(client.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        now, polls = [100.], []
        def request(method, path, **kwargs):
            self.assertTrue(path.endswith('/poll'), 'Waiting upload sent evidence without a permit')
            polls.append(now[0])
            return {'enabled': True, 'run': False, 'assignment': assignment}
        def unavailable(*, timeout):
            now[0] += timeout
            return False
        client.upload_slots = Mock()
        client.upload_slots.acquire.side_effect = unavailable
        self.cloud.request.side_effect = request
        with patch('local_runner.discovery.time.monotonic', side_effect=lambda: now[0]):
            self.assertTrue(client.tick())
            self.assertTrue(client.tick())
        self.assertEqual(polls, [100., 110.])
        self.assertEqual(now[0], 120.)
        self.assertTrue(client.saved)
        client.upload_slots.release.assert_not_called()

    def test_stopping_queued_upload_does_not_take_a_permit_or_drop_evidence(self):
        pool = DiscoveryPool(self.cloud, self.root, workers=2)
        client = pool.clients[0]
        assignment = self.assignment(); self.saved(client, assignment)
        outcome = client.directory() / 'outcome.json'
        atomic_json(outcome, {'state': 'failed', 'errors': {}})
        gate = client.upload_slots
        for _ in range(4): gate.acquire()
        polled, errors = Event(), []
        def request(method, path, **kwargs):
            self.assertTrue(path.endswith('/poll'))
            polled.set()
            return {'enabled': True, 'run': True, 'assignment': assignment}
        def tick():
            try: client.tick()
            except BaseException as error: errors.append(error)
        self.cloud.request.side_effect = request
        client.thread = Thread(target=tick)
        client.thread.start()
        try:
            self.assertTrue(polled.wait(3))
            started = time.monotonic()
            client.stop()
            self.assertLess(time.monotonic() - started, 1)
            self.assertFalse(client.thread.is_alive())
            self.assertFalse(gate.acquire(blocking=False))
            self.assertTrue(client.saved)
            self.assertTrue(outcome.exists())
            self.assertEqual(errors, [])
        finally:
            client.stop_event.set()
            for _ in range(4): gate.release()
            client.thread.join(3)

    def test_upload_capacity_is_released_after_transport_or_packaging_failure(self):
        client = DiscoveryClient(self.cloud, self.root)
        assignment = self.assignment(); self.saved(client, assignment)
        atomic_json(client.directory() / 'outcome.json', {'state': 'failed', 'errors': {}})
        response = {'enabled': True, 'run': True, 'assignment': assignment}
        self.cloud.request.return_value = response
        with patch('app.discovery.remote_bundle.export_bundle', side_effect=OSError('No disk space')):
            with self.assertRaises(OSError): client.tick()
        self.cloud.request.side_effect = [response, CloudError('Website busy', 503)]
        with self.assertRaises(CloudError): client.tick()
        gate = client.upload_slots
        for _ in range(4): self.assertTrue(gate.acquire(blocking=False))
        self.assertFalse(gate.acquire(blocking=False))
        for _ in range(4): gate.release()
        self.assertTrue(client.saved)


if __name__ == '__main__': unittest.main()
