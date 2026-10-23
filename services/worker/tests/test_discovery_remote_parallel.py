"""Slow upload validation cannot stall leases, or weaken publication fencing."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from app.discovery import ledger, remote, remote_bundle
from app.discovery.archive import atomic_json, root
from app.discovery.manager import SHARED_OWNER
import test_discovery_remote as fixtures


class ParallelPublication(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.RemoteDiscoveryTests(methodName='runTest')
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.assignment = self.f.claim()
        self.archive, self.checksum = self.f.package(self.assignment)

    def accept(self):
        a, f = self.assignment, self.f
        return remote.accept_parallel(f.manager, f.owner, f.device, a['job']['id'], a['attempt'],
                                      self.archive, self.checksum)

    def test_slow_validation_leaves_claims_and_heartbeats_available(self):
        entered, release = Event(), Event()
        validate = remote_bundle.validate
        def slow(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            return validate(*args)
        self.f.job(targets=['456'])
        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(remote_bundle, 'validate', side_effect=slow):
            future = pool.submit(self.accept)
            try:
                self.assertTrue(entered.wait(3))
                acquired = self.f.manager.lock.acquire(timeout=.5)
                self.assertTrue(acquired, 'Validation held the supervisor lock')
                try:
                    heartbeat = self.f.poll(job=self.assignment['job']['id'], attempt=self.assignment['attempt'])
                    self.assertEqual(heartbeat['assignment']['attempt'], self.assignment['attempt'])
                    self.assertIsNotNone(self.f.poll(slot=1, slots=2)['assignment'])
                finally:
                    if acquired: self.f.manager.lock.release()
            finally:
                release.set()
            self.assertEqual(future.result(5), {'accepted': True})

    def test_duplicate_uploads_have_isolated_validation_and_one_receipt(self):
        from threading import Barrier
        barrier, folders = Barrier(2), []
        validate = remote_bundle.validate
        def together(archive, folder, job, attempt):
            folders.append(folder)
            barrier.wait(5)
            return validate(archive, folder, job, attempt)
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(remote_bundle, 'validate', side_effect=together):
            results = list(pool.map(lambda _: self.accept(), range(2)))
        self.assertEqual(results, [{'accepted': True}]*2)
        self.assertEqual(len(set(folders)), 2)
        self.assertEqual(ledger.reserved_bytes(), 0)
        self.assertEqual(list((root() / 'incoming').iterdir()), [])
        job = self.f.manager.read(SHARED_OWNER, self.assignment['job']['id'])
        self.assertEqual(job['remote_receipt']['sha256'], self.checksum)
        self.assertEqual(job['state'], 'complete')

    def test_expiry_cancellation_reassignment_and_input_changes_fence_publication(self):
        for change in ('cancelled', 'expired', 'reassigned', 'metadata'):
            with self.subTest(change=change):
                entered, release = Event(), Event()
                validate = remote_bundle.validate
                original = self.f.manager.read(SHARED_OWNER, self.assignment['job']['id'])
                path = self.f.manager.directory(SHARED_OWNER, original['id']) / 'job.json'
                def slow(*args):
                    result = validate(*args)
                    entered.set()
                    self.assertTrue(release.wait(5))
                    return result
                with ThreadPoolExecutor(max_workers=1) as pool, patch.object(remote_bundle, 'validate', side_effect=slow):
                    future = pool.submit(self.accept)
                    try:
                        self.assertTrue(entered.wait(3))
                        with self.f.manager.lock:
                            job = self.f.manager.read(SHARED_OWNER, original['id'])
                            if change == 'cancelled': job['state'] = 'cancelled'
                            elif change == 'expired': job['remote_execution']['expires_at'] = 0
                            elif change == 'reassigned': job['remote_execution']['attempt'] = str(uuid4())
                            else: job['archive_metadata'] = {'changed': True}
                            atomic_json(path, job)
                    finally:
                        release.set()
                    with self.assertRaises(HTTPException) as raised: future.result(5)
                    self.assertEqual(raised.exception.status_code, 409)
                self.assertFalse(path.with_name('outcome.json').exists())
                self.assertNotIn('remote_receipt', self.f.manager.read(SHARED_OWNER, original['id']))
                self.assertEqual(list((root() / 'incoming').iterdir()), [])
                atomic_json(path, original)


if __name__ == '__main__': unittest.main()
