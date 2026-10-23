"""Bounded concurrent searches retain device ownership and independent leases."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.discovery import ledger, remote, remote_bundle, survey
from app.discovery.api import router
from app.discovery.archive import atomic_json
from app.discovery.limits import CapacityError
from app.discovery.manager import DiscoveryManager, SHARED_OWNER
from app.discovery.remote_api import Poll


class RemoteSlotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(self.base)})
        self.env.start()
        self.owner, self.device = str(uuid4()), str(uuid4())
        self.manager = DiscoveryManager()
        self.manager._legacy_reused = True
        survey.control(self.manager, self.owner, 'start')
        self.protocol = remote_bundle.protocol()
        remote.control(self.owner, self.device, True)
        app = FastAPI()
        app.include_router(router(self.manager, lambda: None))
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.env.stop()
        self.temp.cleanup()

    def job(self, target):
        return self.manager.create(SHARED_OWNER, {'targets': [str(target)], 'sectors': [1], 'source': 'auto',
            'period_min': .5, 'period_max': 15, 'trend_days': 2, 'mask_known': False, 'shared': True, 'survey': True})

    def payload(self, **extra):
        return Poll(protocol=self.protocol, platform='linux', name='Test computer', **extra)

    def poll(self, slot=0, slots=2, device=None, **extra):
        with self.manager.lock:
            return remote.poll(self.manager, self.owner, device or self.device,
                               self.payload(slot=slot, slots=slots, **extra))

    def two_claims(self):
        self.job(123)
        self.job(456)
        return [self.poll(slot)['assignment'] for slot in range(2)]

    def test_slot_bounds_and_legacy_defaults(self):
        old = self.payload()
        self.assertEqual((old.slot, old.slots), (0, 1))
        self.assertEqual(self.payload(slot=31, slots=32).slot, 31)
        for values in ({'slot': -1}, {'slot': 32, 'slots': 32}, {'slots': 0}, {'slots': 33},
                       {'slot': 1}, {'slot': True}, {'slots': '2'}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.payload(**values)

    def test_concurrent_slots_claim_distinct_jobs_and_lost_response_recovers(self):
        self.job(123)
        self.job(456)
        url = f'/discovery/{self.owner}/computers/{self.device}/poll'
        def request(slot):
            response = self.client.post(url, json=self.payload(slot=slot, slots=2).model_dump())
            self.assertEqual(response.status_code, 200)
            return response.json()['assignment']
        with ThreadPoolExecutor(max_workers=2) as pool:
            assigned = list(pool.map(request, range(2)))
        self.assertEqual(len({a['job']['id'] for a in assigned}), 2)
        self.assertIsNone(ledger.claim('server'))
        for slot, assignment in enumerate(assigned):
            self.assertEqual(self.poll(slot)['assignment']['attempt'], assignment['attempt'])
            job = self.manager.read(SHARED_OWNER, assignment['job']['id'])
            self.assertEqual(job['remote_execution']['slot'], slot)
        status = remote.status(self.owner)[0]
        self.assertEqual(status['worker_count'], 2)
        self.assertEqual([j['slot'] for j in status['jobs']], [0, 1])
        self.assertEqual(status['job'], status['jobs'][0])

    def test_progress_and_attempt_fences_are_independent(self):
        assigned = self.two_claims()
        for slot, assignment in enumerate(assigned):
            self.poll(slot, job=assignment['job']['id'], attempt=assignment['attempt'], progress=20+slot)
        self.assertEqual([j['progress'] for j in remote.status(self.owner)[0]['jobs']], [20, 21])
        # The upload endpoint needs no slot field: a sibling's attempt cannot
        # publish to this job even though owner/device are both correct.
        with self.assertRaises(HTTPException) as rejected:
            remote.accept(self.manager, self.owner, self.device, assigned[0]['job']['id'],
                          assigned[1]['attempt'], self.base / 'missing.zip', '0'*64)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(len(remote.active_jobs()), 2)

    def test_device_pause_drains_every_slot_and_global_pause_suspends_them(self):
        assigned = self.two_claims()
        self.job(789)
        remote.control(self.owner, self.device, False)
        self.assertTrue(all(self.poll(slot)['run'] for slot in range(2)))
        self.assertIsNone(self.poll(2, slots=3)['assignment'])
        self.assertEqual(remote.status(self.owner)[0]['state'], 'pausing')
        survey.control(self.manager, self.owner, 'pause')
        self.assertTrue(all(not self.poll(slot)['run'] for slot in range(2)))
        self.assertEqual([self.manager.read(SHARED_OWNER, a['job']['id'])['state'] for a in assigned], ['paused', 'paused'])
        survey.control(self.manager, self.owner, 'start')
        self.assertTrue(all(not self.poll(slot, busy=True)['run'] for slot in range(2)))
        self.assertTrue(all(self.poll(slot)['run'] for slot in range(2)))

    def test_expiring_one_slot_does_not_replace_or_renew_its_sibling(self):
        assigned = self.two_claims()
        first = self.manager.read(SHARED_OWNER, assigned[0]['job']['id'])
        second = self.manager.read(SHARED_OWNER, assigned[1]['job']['id'])
        first['remote_execution']['expires_at'] = time.time()-1
        atomic_json(self.manager.directory(SHARED_OWNER, first['id']) / 'job.json', first)
        # Polling another slot must not keep the abandoned one alive.
        self.assertEqual(self.poll(1)['assignment']['attempt'], assigned[1]['attempt'])
        self.assertEqual(self.manager.read(SHARED_OWNER, first['id'])['state'], 'queued')
        replacement = self.poll(0)['assignment']
        self.assertEqual(replacement['job']['id'], first['id'])
        self.assertNotEqual(replacement['attempt'], assigned[0]['attempt'])
        self.assertEqual(self.manager.read(SHARED_OWNER, second['id'])['remote_execution']['attempt'], assigned[1]['attempt'])
        with self.assertRaises(HTTPException):
            remote.accept(self.manager, self.owner, self.device, first['id'], assigned[0]['attempt'],
                          self.base / 'missing.zip', '0'*64)

    def test_restart_restores_each_lease_and_legacy_slot_zero(self):
        assigned = self.two_claims()
        first = self.manager.read(SHARED_OWNER, assigned[0]['job']['id'])
        first['remote_execution'].pop('slot')
        atomic_json(self.manager.directory(SHARED_OWNER, first['id']) / 'job.json', first)
        ledger.reconcile()
        for assignment in assigned:
            self.assertTrue(remote.restore(self.manager, self.manager.read(SHARED_OWNER, assignment['job']['id'])))
        for slot, assignment in enumerate(assigned):
            self.assertEqual(self.poll(slot)['assignment']['attempt'], assignment['attempt'])
        with ledger.connection() as db:
            leases = {row['job']: row['worker'] for row in db.execute('SELECT * FROM leases')}
            self.assertEqual(db.execute('SELECT COUNT(*) FROM reservations').fetchone()[0], 2)
        self.assertEqual(leases, {a['job']['id']: remote.worker_id(self.device, slot) for slot, a in enumerate(assigned)})
        self.assertIsNone(ledger.claim('server'))

    def test_abandoning_one_slot_releases_only_that_assignment(self):
        assigned = self.two_claims()
        response = self.poll(0, job=assigned[0]['job']['id'], attempt=assigned[0]['attempt'], abandon=True)
        self.assertIsNone(response['assignment'])
        self.assertIsNone(self.poll(0)['assignment'])  # Retry delay still applies.
        self.assertEqual(self.poll(1)['assignment']['attempt'], assigned[1]['attempt'])
        with ledger.connection() as db:
            self.assertEqual({r[0] for r in db.execute('SELECT job FROM leases')}, {assigned[1]['job']['id']})
            self.assertEqual({r[0] for r in db.execute('SELECT job FROM reservations')}, {assigned[1]['job']['id']})

    def test_capacity_failure_does_not_leak_second_slot_lease(self):
        self.job(123)
        self.job(456)
        first = self.poll(0)['assignment']
        with patch.object(remote, 'check_capacity', side_effect=CapacityError('No space')):
            self.assertIsNone(self.poll(1)['assignment'])
        with ledger.connection() as db:
            self.assertEqual({r[0] for r in db.execute('SELECT job FROM leases')}, {first['job']['id']})
        self.assertEqual(len(remote.active_jobs()), 1)

    def test_capacity_counts_slots_only_for_recent_enabled_compatible_idle_devices(self):
        self.poll(slots=4)
        self.assertEqual(remote.capacity(), 4)
        self.poll(slots=4, busy=True)
        self.assertEqual(remote.capacity(), 0)
        self.poll(slots=4)
        data = remote.read_device(self.owner, self.device)
        for change in ({'last_seen_at': time.time()-46}, {'update_required': True}, {'enabled': False}):
            atomic_json(remote.device_path(self.owner, self.device), {**data, **change})
            self.assertEqual(remote.capacity(), 0)
        atomic_json(remote.device_path(self.owner, self.device), data)
        for _ in range(3):
            device = str(uuid4())
            remote.control(self.owner, device, True)
            self.poll(slots=32, device=device)
        self.assertEqual(remote.capacity(), 64)


if __name__ == '__main__': unittest.main()
