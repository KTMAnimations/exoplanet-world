"""Native computation reserves less space without weakening publication budgets."""
from concurrent.futures import ThreadPoolExecutor
import time
import unittest
from unittest.mock import patch

from app.discovery import ledger, limits, remote, remote_bundle
from app.discovery.archive import atomic_json
from app.discovery.evidence import snapshot_source
from app.discovery.manager import SHARED_OWNER
import test_discovery_remote as remote_fixtures


class RemoteReservationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = remote_fixtures.RemoteDiscoveryTests(methodName='runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def reservations(self):
        with ledger.connection() as db:
            return {r['job']: r['bytes'] for r in db.execute('SELECT * FROM reservations')}

    def test_concurrent_compute_claims_obey_quota_without_reserving_upload_maximum(self):
        f = self.fixture
        remote.control(f.owner, f.device, True)
        jobs = [f.job(targets=[str(target)]) for target in (123, 456, 789)]
        for job in jobs:
            snapshot_source(f.manager.directory(SHARED_OWNER, job['id']), {})
        quota = ledger.evidence_bytes() + limits.JOB_BYTES + 2 * remote.COMPUTE_RESERVATION_BYTES + 1024**2

        def claim(slot):
            with f.manager.lock:
                return f.poll(slot=slot, slots=3)

        with patch.object(limits, 'EVIDENCE_BYTES', quota):
            with ThreadPoolExecutor(max_workers=3) as pool:
                responses = list(pool.map(claim, range(3)))
            assigned = [r['assignment'] for r in responses if r['assignment']]
            self.assertEqual(len(assigned), 2)
            self.assertEqual(len({a['job']['id'] for a in assigned}), 2)
            self.assertEqual(set(self.reservations().values()), {64 * 1024**2})
            self.assertLessEqual(ledger.evidence_bytes() + ledger.reserved_bytes(), quota - limits.JOB_BYTES)
            with ledger.connection() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM leases').fetchone()[0], 2)
            for slot, response in enumerate(responses):
                if response['assignment']:
                    again = claim(slot)['assignment']
                    self.assertEqual(again['attempt'], response['assignment']['attempt'])
                    job = f.manager.read(SHARED_OWNER, again['job']['id'])
                    self.assertEqual(job['remote_execution']['reservation_bytes'], remote.COMPUTE_RESERVATION_BYTES)
        self.assertEqual(remote.JOB_BYTES, limits.JOB_BYTES)
        self.assertEqual(remote_bundle.JOB_BYTES, limits.JOB_BYTES)
        self.assertLess(remote.COMPUTE_RESERVATION_BYTES, limits.JOB_BYTES)

    def test_restore_preserves_new_compute_reservation_and_same_attempt(self):
        f = self.fixture
        assigned = f.claim()
        ledger.reconcile()
        job = f.manager.read(SHARED_OWNER, assigned['job']['id'])
        self.assertTrue(remote.restore(f.manager, job))
        self.assertEqual(self.reservations(), {job['id']: remote.COMPUTE_RESERVATION_BYTES})
        self.assertEqual(f.poll()['assignment']['attempt'], assigned['attempt'])
        self.assertIsNone(ledger.claim('another-worker', remote=True))

    def test_full_compute_batch_can_publish_after_metadata_growth(self):
        f = self.fixture
        remote.control(f.owner, f.device, True)
        jobs = [f.job(sectors=[sector]) for sector in (1, 2, 3)]
        for job in jobs:
            snapshot_source(f.manager.directory(SHARED_OWNER, job['id']), {})
        quota = ledger.evidence_bytes() + limits.JOB_BYTES + 2 * remote.COMPUTE_RESERVATION_BYTES + 64 * 1024
        with patch.object(limits, 'EVIDENCE_BYTES', quota):
            assigned = [f.poll(slot=slot, slots=3)['assignment'] for slot in range(2)]
            self.assertTrue(all(assigned))
            self.assertIsNone(f.poll(slot=2, slots=3)['assignment'])
            for assignment in assigned:
                job = f.manager.read(SHARED_OWNER, assignment['job']['id'])
                job['archive_note'] = 'x' * (16 * 1024)
                atomic_json(f.manager.directory(SHARED_OWNER, job['id']) / 'job.json', job)
            # A full 512 MiB of admission headroom, rather than exactly the
            # 448 MiB upgrade, tolerates persisted metadata after each claim.
            for index, assignment in enumerate(assigned):
                package, checksum = f.package(assignment)
                self.assertTrue(f.accept(assignment, package, checksum)['accepted'])
                self.assertEqual(len(self.reservations()), len(assigned) - index - 1)
                self.assertLessEqual(ledger.evidence_bytes() + ledger.reserved_bytes(), quota)
            self.assertEqual(self.reservations(), {})

    def test_restore_legacy_and_unrecognized_policy_use_full_reservation(self):
        f = self.fixture
        assigned = f.claim()
        job = f.manager.read(SHARED_OWNER, assigned['job']['id'])
        path = f.manager.directory(SHARED_OWNER, job['id']) / 'job.json'
        for value in (None, 0, -1, True, str(remote.COMPUTE_RESERVATION_BYTES),
                      float(remote.COMPUTE_RESERVATION_BYTES), 128 * 1024**2, limits.JOB_BYTES,
                      limits.JOB_BYTES + 1):
            with self.subTest(value=value):
                if value is None:
                    job['remote_execution'].pop('reservation_bytes', None)
                else:
                    job['remote_execution']['reservation_bytes'] = value
                atomic_json(path, job)
                ledger.release(job['id'])
                self.assertTrue(remote.restore(f.manager, job))
                self.assertEqual(self.reservations(), {job['id']: limits.JOB_BYTES})

    def test_failed_publication_upgrade_keeps_original_reservation_and_evidence(self):
        f = self.fixture
        assigned = f.claim()
        package, checksum = f.package(assigned)
        directory = f.manager.directory(SHARED_OWNER, assigned['job']['id'])
        original = (directory / 'job.json').read_bytes()
        quota = ledger.evidence_bytes() + remote.COMPUTE_RESERVATION_BYTES + 1024**2
        with patch.object(limits, 'EVIDENCE_BYTES', quota), \
                patch.object(remote_bundle, 'validate', wraps=remote_bundle.validate) as validate:
            with self.assertRaises(limits.CapacityError):
                f.accept(assigned, package, checksum)
            validate.assert_not_called()
        self.assertEqual((directory / 'job.json').read_bytes(), original)
        self.assertEqual(self.reservations(), {assigned['job']['id']: remote.COMPUTE_RESERVATION_BYTES})
        self.assertFalse((directory / '.remote-publication.json').exists())
        self.assertFalse((directory / '.remote-evidence').exists())
        self.assertFalse((directory / 'result-123.json').exists())
        self.assertEqual(remote_bundle.digest(package), checksum)
        current = f.manager.read(SHARED_OWNER, assigned['job']['id'])
        self.assertNotIn('remote_receipt', current)
        self.assertEqual(current['remote_execution']['attempt'], assigned['attempt'])

    def test_capacity_http_retry_renews_attempt_then_accepts_unchanged_package(self):
        f = self.fixture
        assigned = f.claim()
        package, checksum = f.package(assigned)
        url = f"/discovery/{f.owner}/computers/{f.device}/results/{assigned['job']['id']}"
        headers = {'content-type': 'application/zip', 'x-local-attempt': assigned['attempt'],
                   'x-content-sha256': checksum}
        job = f.manager.read(SHARED_OWNER, assigned['job']['id'])
        job['remote_execution']['expires_at'] = time.time() + 15
        atomic_json(f.manager.directory(SHARED_OWNER, job['id']) / 'job.json', job)
        quota = ledger.evidence_bytes() + remote.COMPUTE_RESERVATION_BYTES + 1024**2
        with patch.object(limits, 'EVIDENCE_BYTES', quota):
            for _ in range(2):
                response = f.client.post(url, content=package.read_bytes(), headers=headers)
                self.assertEqual(response.status_code, 507, response.text)
                self.assertEqual(self.reservations(), {job['id']: remote.COMPUTE_RESERVATION_BYTES})
                heartbeat = f.poll(job=job['id'], attempt=assigned['attempt'], progress=100)
                self.assertEqual(heartbeat['assignment']['attempt'], assigned['attempt'])
                self.assertGreater(heartbeat['assignment']['expires_at'], job['remote_execution']['expires_at'])
                self.assertNotIn('remote_receipt', f.manager.read(SHARED_OWNER, job['id']))
        self.assertEqual(remote_bundle.digest(package), checksum)
        with patch.object(remote, 'check_capacity', wraps=remote.check_capacity) as capacity:
            accepted = f.client.post(url, content=package.read_bytes(), headers=headers)
            self.assertEqual(accepted.status_code, 200, accepted.text)
            capacity.assert_any_call(limits.JOB_BYTES, job_id=job['id'])
        self.assertEqual(self.reservations(), {})
        final = f.manager.read(SHARED_OWNER, job['id'])
        self.assertEqual(final['state'], 'complete')
        self.assertEqual(final['remote_receipt']['sha256'], checksum)
        self.assertTrue(package.exists())


if __name__ == '__main__':
    unittest.main()
