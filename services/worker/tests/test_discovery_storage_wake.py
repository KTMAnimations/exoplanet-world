"""Reservation release wakes discovery without bypassing storage or retry guards."""
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.discovery import ledger, limits, remote, survey
from app.discovery.archive import atomic_json
from app.discovery.manager import DiscoveryManager, SHARED_OWNER, local_search_count


class StorageWakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': self.temp.name}))
        self.now = 1_790_000_000.
        self.enterContext(patch('time.time', return_value=self.now))
        self.enterContext(patch.object(limits, 'EVIDENCE_BYTES', 32*limits.JOB_BYTES))
        for name in ('observations', 'released_sectors', 'star_details'):
            self.enterContext(patch.object(survey, name, side_effect=AssertionError('Unexpected archive request')))
        self.manager = DiscoveryManager()
        self.addCleanup(self.manager.stop)
        self.manager._legacy_reused = True
        self.owner, self.device = str(uuid4()), str(uuid4())
        survey.control(self.manager, self.owner, 'start')
        helper = remote.control(self.owner, self.device, True)
        atomic_json(remote.device_path(self.owner, self.device),
                    {**helper, 'last_seen_at': self.now, 'slots': 14, 'busy': False, 'update_required': False})
        self.path = survey.directory(SHARED_OWNER) / 'survey.json'
        state = survey.shared_state()
        state.update(pending=[{'tic': str(1000+i), 'sector': 1} for i in range(40)],
                     page=7, sector_index=2, schedule_turn=0, next_check=0)
        atomic_json(self.path, state)

    def fill_capacity(self):
        amount = limits.EVIDENCE_BYTES-ledger.evidence_bytes()
        ledger.reserve('other-active-searches', amount, limits.EVIDENCE_BYTES)

    def assert_immediate_recovery(self, action, expected):
        self.fill_capacity()
        action(self.manager)
        waiting = survey.shared_state()
        self.assertEqual(waiting['wait_reason'], 'storage')
        self.assertEqual(waiting['next_check'], self.now+limits.RETRY_SECONDS)
        self.assertEqual(ledger.job_count(active=True), 0)
        ledger.release('other-active-searches')
        action(self.manager)
        self.assertEqual(time.time(), self.now, 'Recovery must not require advancing the retry clock')
        state = survey.shared_state()
        self.assertEqual(local_search_count(), expected)
        self.assertEqual(len(state['pending']), 40-expected)
        self.assertEqual((state['page'], state['sector_index']), (7, 2))
        self.assertEqual(state['next_check'], 0)
        self.assertNotIn('wait_reason', state)

    def test_cached_refill_wakes_as_soon_as_reservations_release(self):
        self.assert_immediate_recovery(survey.refill_cached, 28)

    def test_normal_advance_wakes_as_soon_as_reservations_release(self):
        remote.control(self.owner, self.device, False)
        self.assert_immediate_recovery(survey.advance, 1)

    def test_full_storage_keeps_backoff_without_trimming_scans_or_http(self):
        self.fill_capacity()
        survey.refill_cached(self.manager)
        waiting = survey.shared_state()
        with patch.object(survey, 'check_capacity', side_effect=AssertionError('Retried full admission')), \
             patch('app.discovery.archive.trim_cache', side_effect=AssertionError('Repeated cache scan')), \
             patch.object(Path, 'rglob', side_effect=AssertionError('Historical evidence scan')):
            for _ in range(10):
                self.assertEqual(survey.refill_cached(self.manager), 0)
                survey.advance(self.manager)
        state = survey.shared_state()
        self.assertEqual(state['pending'], waiting['pending'])
        self.assertEqual(state['next_check'], waiting['next_check'])
        self.assertEqual(state['wait_reason'], 'storage')
        self.assertEqual(ledger.job_count(active=True), 0)

    def test_free_disk_guard_must_recover_as_well_as_quota(self):
        self.fill_capacity()
        survey.refill_cached(self.manager)
        ledger.release('other-active-searches')
        with patch('app.discovery.manager.shutil.disk_usage',
                   return_value=SimpleNamespace(free=limits.FREE_BYTES+limits.JOB_BYTES-1)), \
             patch.object(survey, 'check_capacity', side_effect=AssertionError('Retried below free-space floor')):
            self.assertEqual(survey.refill_cached(self.manager), 0)
            survey.advance(self.manager)
        self.assertEqual(local_search_count(), 0)
        self.assertEqual(survey.refill_cached(self.manager), 28)

    def test_http_retry_and_archive_cycle_deadlines_do_not_end_early(self):
        for reason in ('retry', None):
            with self.subTest(reason=reason):
                state = survey.shared_state()
                state.update(state='waiting', next_check=self.now+300)
                if reason: state['wait_reason'] = reason
                else: state.pop('wait_reason', None)
                atomic_json(self.path, state)
                self.assertEqual(survey.refill_cached(self.manager), 0)
                survey.advance(self.manager)
                self.assertEqual(survey.shared_state()['next_check'], self.now+300)
                self.assertEqual(local_search_count(), 0)

    def delayed_job(self, tic, reason='storage'):
        job = self.manager.create(SHARED_OWNER, survey.search_request({'tic': tic, 'sector': 1}))
        job.update(pause_reason=reason, capacity_retry_at=self.now+300)
        atomic_json(self.manager.directory(SHARED_OWNER, job['id']) / 'job.json', job)
        return job

    def test_queued_storage_jobs_wake_but_other_retry_delays_and_evidence_stay(self):
        delayed = self.delayed_job('2000')
        unrelated = self.delayed_job('2001', reason=None)
        folder = self.manager.directory(SHARED_OWNER, delayed['id'])
        evidence = folder / 'curve-2000.npz'
        evidence.write_bytes(b'retained evidence')
        ledger.track_file(evidence)
        self.fill_capacity()
        self.assertEqual(self.manager.wake_storage_waiters(), 0)
        self.assertIsNone(ledger.claim('remote-test', remote=True))
        ledger.release('other-active-searches')
        self.assertEqual(self.manager.wake_storage_waiters(), 1)
        self.assertEqual(self.manager.wake_storage_waiters(), 0)
        self.assertEqual(ledger.claim('remote-test', remote=True)['id'], delayed['id'])
        self.assertEqual(self.manager.read(SHARED_OWNER, unrelated['id'])['capacity_retry_at'], self.now+300)
        self.assertEqual(evidence.read_bytes(), b'retained evidence')

    def test_refill_wakes_existing_queue_before_adding_new_targets(self):
        delayed = [self.delayed_job(str(2000+i)) for i in range(28)]
        self.assertEqual(local_search_count(), 0)
        self.assertEqual(survey.refill_cached(self.manager), 0)
        self.assertEqual(local_search_count(), 28)
        self.assertEqual({row['id'] for row in ledger.jobs(state='queued')}, {job['id'] for job in delayed})
        self.assertEqual(len(survey.shared_state()['pending']), 40)

    def test_pause_and_stop_keep_storage_waiters_dormant(self):
        delayed = self.delayed_job('2000')
        survey.control(self.manager, self.owner, 'pause')
        self.assertEqual(survey.refill_cached(self.manager), 0)
        survey.advance(self.manager)
        self.assertEqual(self.manager.read(SHARED_OWNER, delayed['id'])['capacity_retry_at'], self.now+300)
        survey.control(self.manager, self.owner, 'start')
        self.manager.stopping.set()
        self.assertEqual(survey.refill_cached(self.manager), 0)
        self.assertEqual(self.manager.read(SHARED_OWNER, delayed['id'])['capacity_retry_at'], self.now+300)


if __name__ == '__main__':
    unittest.main()
