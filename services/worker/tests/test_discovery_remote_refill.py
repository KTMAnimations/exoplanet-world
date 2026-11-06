"""Foreground server observations must not starve idle connected computers."""
import os
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.discovery import ledger, remote, survey
from app.discovery.archive import atomic_json
from app.discovery.execution import WorkerPool, Worker
from app.discovery.manager import DiscoveryManager, SHARED_OWNER


class RemoteRefillTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': self.temp.name})
        self.env.start()
        self.owner, self.device = str(uuid4()), str(uuid4())
        self.manager = DiscoveryManager(lambda: True)
        self.manager._legacy_reused = True
        survey.control(self.manager, self.owner, 'start')
        state = survey.shared_state()
        state.update(pending=[{'tic': '123', 'sector': 1}], schedule_turn=0)
        atomic_json(survey.directory(SHARED_OWNER) / 'survey.json', state)

    def tearDown(self):
        self.manager.stop()
        self.env.stop()
        self.temp.cleanup()

    def connected_helper(self, **extra):
        data = remote.control(self.owner, self.device, True)
        data.update(last_seen_at=time.time(), slots=2, update_required=False, busy=False)
        data.update(extra)
        atomic_json(remote.device_path(self.owner, self.device), data)

    def cycle(self):
        """Run one real supervisor tick and its scheduling pass, with no I/O fixture."""
        ticks = []
        original_tick, original_advance = WorkerPool.tick, survey.advance
        def tick(pool, enabled, busy):
            ticks.append((enabled, busy))
            return original_tick(pool, enabled, busy)
        def advance(context):
            original_advance(context)
            # Make storage reconciliation due so its busy guard is exercised.
            self.manager._next_storage_reconciliation = 0
        with patch.object(self.manager.stopping, 'wait', side_effect=[False, True]), \
             patch.object(WorkerPool, 'tick', new=tick), \
             patch.object(Worker, 'assign') as assign, \
             patch('app.discovery.survey.refill_cached'), \
             patch.object(self.manager, 'drain_stages') as drain, \
             patch('app.discovery.investigations.maintain') as investigate, \
             patch('app.discovery.survey.advance', side_effect=advance) as schedule, \
             patch('app.discovery.survey.watch_new_data') as monitor, \
             patch('app.discovery.ledger.reconcile_storage') as storage, \
             patch('app.discovery.survey.observations', side_effect=AssertionError('Unexpected archive request')):
            self.manager._loop()
            if self.manager._maintenance:
                self.manager._maintenance.join(5)
                self.assertFalse(self.manager._maintenance.is_alive())
            assign.assert_not_called()
            return {'ticks': ticks, 'schedule': schedule.call_count, 'drain': drain.call_count,
                    'investigate': investigate.call_count, 'monitor': monitor.call_count,
                    'storage': storage.call_count}

    def test_server_busy_without_helpers_keeps_scheduling_idle(self):
        result = self.cycle()
        self.assertEqual(result, {'ticks': [(True, True)], 'schedule': 0, 'drain': 0,
                                  'investigate': 0, 'monitor': 0, 'storage': 0})
        self.assertEqual(ledger.jobs(state={'queued'}), [])

    def test_server_busy_refills_local_initial_searches_but_does_not_run_numerics(self):
        self.connected_helper()
        self.manager.create(SHARED_OWNER, {'targets': ['456'], 'sectors': [1], 'shared': True, 'survey': True})
        result = self.cycle()
        self.assertEqual(result, {'ticks': [(True, True)], 'schedule': 1, 'drain': 0,
                                  'investigate': 0, 'monitor': 0, 'storage': 0})
        queued = ledger.jobs(shared=True, operation='search', state={'queued'})
        self.assertEqual(len(queued), 2)
        self.assertEqual({tuple(row['data']['targets']) for row in queued}, {('123',), ('456',)})
        self.assertTrue(all(row['data']['survey'] for row in queued))
        self.assertEqual(ledger.reserved_bytes(), 0)
        self.assertTrue(self.manager.blocked_by_observations)

    def test_paused_survey_does_not_refill_connected_helpers(self):
        self.connected_helper()
        survey.control(self.manager, self.owner, 'pause')
        result = self.cycle()
        self.assertEqual(result['ticks'], [(False, True)])
        self.assertEqual(result['schedule'], 0)
        self.assertEqual(ledger.jobs(state={'queued'}), [])

    def test_paused_idle_server_skips_catalog_and_historical_scans(self):
        self.manager.busy = lambda: False
        survey.control(self.manager, self.owner, 'pause')
        result = self.cycle()
        self.assertEqual(result, {'ticks': [(False, False)], 'schedule': 0, 'drain': 0,
                                  'investigate': 0, 'monitor': 0, 'storage': 0})

    def test_offline_or_busy_helpers_do_not_start_foreground_maintenance(self):
        for extra in ({'last_seen_at': time.time()-46}, {'busy': True}, {'enabled': False}, {'update_required': True}):
            with self.subTest(extra=extra):
                self.connected_helper(**extra)
                result = self.cycle()
                self.assertEqual(result['schedule'], 0)
                self.assertEqual(result['ticks'], [(True, True)])
        self.assertEqual(ledger.jobs(state={'queued'}), [])


if __name__ == '__main__': unittest.main()
