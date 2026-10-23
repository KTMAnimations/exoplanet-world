"""Cached initial searches refill independently of slow archive monitoring."""
import os
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.discovery import ledger, remote, survey
from app.discovery.archive import atomic_json
from app.discovery.limits import CapacityError
from app.discovery.manager import DiscoveryManager, SHARED_OWNER, local_search_count


class CachedRefillTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': self.temp.name})
        self.env.start()
        self.owner, self.device = str(uuid4()), str(uuid4())
        self.manager = DiscoveryManager()
        self.manager._legacy_reused = True
        survey.control(self.manager, self.owner, 'start')
        self.helper(14)

    def tearDown(self):
        self.manager.stop()
        self.env.stop()
        self.temp.cleanup()

    def helper(self, slots):
        data = remote.control(self.owner, self.device, True)
        data.update(last_seen_at=time.time(), slots=slots, busy=False, update_required=False)
        atomic_json(remote.device_path(self.owner, self.device), data)

    def pending(self, targets=None, count=40, **extra):
        state = survey.shared_state()
        state.update(pending=targets if targets is not None else [{'tic': str(1000+i), 'sector': 1} for i in range(count)],
                     state='running', next_check=0, **extra)
        atomic_json(survey.directory(SHARED_OWNER) / 'survey.json', state)

    def test_supervisor_fills_fourteen_workers_plus_buffer_while_monitor_is_blocked(self):
        self.pending(page=7, sector_index=3)
        entered, release = Event(), Event()
        def monitoring():
            entered.set()
            release.wait(5)
        monitor = Thread(target=monitoring)
        monitor.start()
        self.manager._maintenance = monitor
        self.assertTrue(entered.wait(1))
        try:
            with patch.object(self.manager.stopping, 'wait', side_effect=[False, True]), \
                 patch('app.discovery.execution.WorkerPool.tick'), \
                 patch('app.discovery.survey.advance') as advance, \
                 patch('app.discovery.survey.observations', side_effect=AssertionError('Refill performed HTTP')), \
                 patch('app.discovery.survey.released_sectors', side_effect=AssertionError('Refill enumerated archive')), \
                 patch('app.discovery.survey.star_details', side_effect=AssertionError('Refill fetched stars')):
                self.manager._loop()
            self.assertTrue(monitor.is_alive())
            advance.assert_not_called()
            self.assertEqual(local_search_count(), 28)
            self.assertEqual(len(survey.shared_state()['pending']), 12)
            self.assertEqual(survey.shared_state()['page'], 7)
            self.assertEqual(survey.shared_state()['sector_index'], 3)
        finally:
            release.set()
            monitor.join(5)

    def test_batch_and_headroom_bounds_do_not_expand_the_total_queue(self):
        self.helper(32)
        self.pending(count=100)
        self.assertEqual(survey.refill_cached(self.manager), 32)
        self.assertEqual(survey.refill_cached(self.manager), 32)
        self.assertEqual(survey.refill_cached(self.manager), 0)
        self.assertEqual(local_search_count(), 64)
        self.assertLessEqual(ledger.job_count(active=True), (self.manager.worker_count+32)*4)
        self.assertEqual(len(survey.shared_state()['pending']), 36)

    def test_completed_duplicates_and_active_hosts_follow_existing_selection_rules(self):
        completed_request = survey.search_request({'tic': '123', 'sector': 1})
        completed = self.manager.create(SHARED_OWNER, completed_request)
        atomic_json(self.manager.directory(SHARED_OWNER, completed['id']) / 'job.json', {**completed, 'state': 'complete'})
        active = self.manager.create(SHARED_OWNER, survey.search_request({'tic': '456', 'sector': 1}))
        self.pending([{'tic': '123', 'sector': 1}, {'tic': '456', 'sector': 1},
                      {'tic': '456', 'sector': 2}, {'tic': '789', 'sector': 1}])
        self.assertEqual(survey.refill_cached(self.manager), 1)
        queued = ledger.jobs(shared=True, operation='search', state={'queued'})
        self.assertEqual({row['data']['targets'][0] for row in queued}, {'456', '789'})
        self.assertEqual(survey.shared_state()['duplicates_skipped'], 1)
        self.assertEqual(survey.shared_state()['pending'], [{'tic': '456', 'sector': 1}, {'tic': '456', 'sector': 2}])
        self.assertTrue(self.manager.read(SHARED_OWNER, completed['id']))
        self.assertTrue(self.manager.read(SHARED_OWNER, active['id']))
        self.assertEqual(survey.refill_cached(self.manager), 0)

    def test_pause_stop_offline_and_backoff_keep_cached_targets(self):
        self.pending(count=3)
        survey.control(self.manager, self.owner, 'pause')
        self.assertEqual(survey.refill_cached(self.manager), 0)
        survey.control(self.manager, self.owner, 'start')
        self.manager.stopping.set()
        self.assertEqual(survey.refill_cached(self.manager), 0)
        self.manager.stopping.clear()
        remote.control(self.owner, self.device, False)
        self.assertEqual(survey.refill_cached(self.manager), 0)
        self.helper(14)
        state = survey.shared_state()
        state.update(next_check=time.time()+300, wait_reason='retry')
        atomic_json(survey.directory(SHARED_OWNER) / 'survey.json', state)
        self.assertEqual(survey.refill_cached(self.manager), 0)
        self.assertEqual(len(survey.shared_state()['pending']), 3)
        self.assertEqual(ledger.job_count(active=True), 0)

    def test_storage_pressure_retains_targets_and_applies_existing_backoff(self):
        self.pending(count=3)
        with patch('app.discovery.survey.check_capacity', side_effect=CapacityError('No room')):
            self.assertEqual(survey.refill_cached(self.manager), 0)
        self.assertEqual(ledger.job_count(active=True), 0)
        self.assertEqual(len(survey.shared_state()['pending']), 3)
        self.assertEqual(survey.shared_state()['wait_reason'], 'storage')
        self.assertGreater(survey.shared_state()['next_check'], time.time())

    def test_stop_during_batch_prevents_further_admission(self):
        self.pending(count=3)
        original = self.manager.create
        def create(owner, request):
            job = original(owner, request)
            self.manager.stopping.set()
            return job
        with patch.object(self.manager, 'create', side_effect=create):
            self.assertEqual(survey.refill_cached(self.manager), 1)
        self.assertEqual(ledger.job_count(active=True), 1)
        self.assertEqual(len(survey.shared_state()['pending']), 2)

    def test_refill_waits_for_inventory_publication_without_losing_cursor_or_targets(self):
        self.pending(count=0)
        entered, release = Event(), Event()
        products = [{'target_name': str(tic), 'sequence_number': 1, 'provenance_name': 'SPOC',
                     'dataURL': f'mast:TESS/product/{tic}_lc.fits'} for tic in (123, 456, 789)]
        def observations(**kwargs):
            entered.set()
            release.wait(5)
            return {'data': products, 'paging': {'pagesFiltered': 2}}
        with patch('app.discovery.survey.observations', side_effect=observations), \
             patch('app.discovery.survey.released_sectors', return_value={'sectors': [1]}), \
             patch('app.discovery.survey.star_details', return_value={}):
            inventory = Thread(target=survey.advance, args=(self.manager,))
            inventory.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(survey.refill_cached(self.manager), 0)
            finally:
                release.set()
                inventory.join(5)
            self.assertFalse(inventory.is_alive())
        self.assertEqual(survey.shared_state()['page'], 2)
        self.assertEqual(survey.refill_cached(self.manager), 3)
        self.assertEqual(survey.shared_state()['page'], 2)
        self.assertEqual(survey.shared_state()['pending'], [])
        self.assertEqual({row['data']['targets'][0] for row in ledger.jobs(operation='search')}, {'123', '456', '789'})


if __name__ == '__main__': unittest.main()
