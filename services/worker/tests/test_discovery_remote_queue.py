"""Connected computers retain bounded queue space beside paused server stages."""
import os
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.discovery import ledger, remote, survey
from app.discovery.archive import atomic_json
from app.discovery.manager import DiscoveryManager, QueueFull, SHARED_OWNER, local_search_count


class RemoteQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': self.temp.name})
        self.env.start()
        self.manager = DiscoveryManager()
        self.manager.worker_count = 2
        self.manager._legacy_reused = True
        self.owner, self.device = str(uuid4()), str(uuid4())
        survey.control(self.manager, self.owner, 'start')
        self.counter = 1000

    def tearDown(self):
        self.manager.stop()
        self.env.stop()
        self.temp.cleanup()

    def helper(self, slots=2):
        data = remote.control(self.owner, self.device, True)
        data.update(last_seen_at=time.time(), slots=slots, busy=False, update_required=False)
        atomic_json(remote.device_path(self.owner, self.device), data)

    def request(self, initial=False, **extra):
        self.counter += 1
        return {'targets': [str(self.counter)], 'sectors': [1], 'shared': True, 'survey': True,
                'source': 'auto', 'period_min': .5, 'period_max': 15, 'trend_days': 2, 'mask_known': False,
                **({} if initial else {'operation': 'followup', 'parent_job': str(uuid4()), 'parent_key': str(uuid4())}), **extra}

    def create(self, initial=False, **extra):
        return self.manager.create(SHARED_OWNER, self.request(initial, **extra))

    def complete(self, job, result=None):
        job = {**job, 'state': 'complete'}
        directory = self.manager.directory(SHARED_OWNER, job['id'])
        if result is not None:
            atomic_json(directory / f"result-{job['targets'][0]}.json", result)
        atomic_json(directory / 'job.json', job)
        return job

    def pending_targets(self):
        state = survey.shared_state()
        state.update(pending=[{'tic': str(target), 'sector': 1} for target in range(2000, 2008)], schedule_turn=1)
        atomic_json(survey.directory(SHARED_OWNER) / 'survey.json', state)

    def test_no_helper_keeps_a_place_per_worker_for_new_stars_inside_the_total_queue_limit(self):
        stages = [self.create() for _ in range(10)]
        with self.assertRaises(QueueFull): self.create()
        initial = [self.create(True) for _ in range(2)]
        for kind in (True, False):
            with self.assertRaises(QueueFull): self.create(kind)
        self.assertEqual(ledger.job_count(active=True), 12)
        self.assertEqual({row['id'] for row in ledger.jobs()}, {job['id'] for job in stages + initial})

    def test_initial_headroom_stays_inside_hard_cap_and_cannot_be_borrowed_by_other_work(self):
        self.helper()
        for _ in range(12): self.create()
        with self.assertRaises(QueueFull): self.create()
        for extra in ({'parent_job': str(uuid4())}, {'investigation_id': str(uuid4())}, {'survey': False}):
            with self.subTest(extra=extra), self.assertRaises(QueueFull): self.create(True, **extra)
        initial = [self.create(True) for _ in range(4)]
        self.assertEqual(ledger.job_count(active=True), 16)
        self.assertEqual(local_search_count(), 4)
        with self.assertRaises(QueueFull): self.create(True)
        self.complete(initial[0])
        with self.assertRaises(QueueFull): self.create()
        self.create(True)
        self.assertEqual(ledger.job_count(active=True), 16)
        self.assertEqual(local_search_count(), 4)

    def test_survey_refills_initial_floor_above_soft_all_stage_backlog(self):
        self.helper()
        for _ in range(12): self.create()
        self.pending_targets()
        with patch('app.discovery.background_followup.schedule') as followup, \
             patch('app.discovery.recheck.schedule') as recheck, \
             patch('app.discovery.survey.observations', side_effect=AssertionError('Unexpected network')):
            for _ in range(5): survey.advance(self.manager)
        followup.assert_not_called()
        recheck.assert_not_called()
        self.assertEqual(local_search_count(), 4)
        self.assertEqual(ledger.job_count(active=True), 16)
        self.assertEqual(len(survey.shared_state()['pending']), 4)
        initial = ledger.jobs(shared=True, operation='search')[0]['data']
        self.complete(initial)
        survey.advance(self.manager)
        self.assertEqual(local_search_count(), 4)
        self.assertEqual(ledger.job_count(active=True), 16)
        self.assertEqual(len(survey.shared_state()['pending']), 3)

    def test_server_held_or_delayed_searches_do_not_fill_helper_headroom(self):
        self.helper()
        for state in ('running', 'paused'):
            job = self.create(True)
            atomic_json(self.manager.directory(SHARED_OWNER, job['id']) / 'job.json', {**job, 'state': state})
        delayed = self.create(True)
        atomic_json(self.manager.directory(SHARED_OWNER, delayed['id']) / 'job.json',
                    {**delayed, 'capacity_retry_at': time.time()+60})
        self.assertEqual(local_search_count(), 0)
        for _ in range(9): self.create()
        with self.assertRaises(QueueFull): self.create()
        self.pending_targets()
        for _ in range(4): survey.advance(self.manager)
        self.assertEqual(local_search_count(), 4)
        self.assertEqual(ledger.job_count(active=True), 16)

    def test_completed_followup_intent_survives_defer_restart_and_eventual_drain(self):
        self.helper()
        stages = [self.create() for _ in range(12)]
        parent = self.create(True)
        result = {'tic': parent['targets'][0], 'candidates': [{'rank': 1, 'period_days': 3.1,
                  'depth_ppm': 1000., 'transits': 3, 'matches': [], 'vetting': {'status': 'clear', 'checks': []}}],
                  'followup': {'status': 'pending'}, 'known': {'checks': []}}
        parent = self.complete(parent, result)
        self.manager.completed_stages(parent)
        self.assertEqual(len(ledger.pending_stages()), 1)
        self.assertEqual(ledger.jobs(parent=parent['id'], operation='followup'), [])
        self.assertTrue(self.manager.read(SHARED_OWNER, parent['id'])['stages_queued'])
        ledger.reconcile()
        self.manager.completed_stages(self.manager.read(SHARED_OWNER, parent['id']))
        self.manager.drain_stages()
        self.assertEqual(len(ledger.pending_stages()), 1)
        # Reconciliation must still publish the saved parent and refill helpers.
        self.pending_targets()
        survey.advance(self.manager)
        self.assertEqual(local_search_count(), 1)
        self.assertEqual(len(ledger.pending_stages()), 1)
        self.assertEqual(survey.entries(self.owner)[0]['job_id'], parent['id'])
        # Stop remote admission and free enough real queue space; the durable
        # intent becomes one child, and repeated drain calls cannot duplicate it.
        remote.control(self.owner, self.device, False)
        self.complete(stages[0])
        self.complete(stages[1])
        self.complete(stages[2])  # without a computer, a second worker's new-star place stays free
        self.manager.drain_stages()
        self.manager.drain_stages()
        self.assertEqual(ledger.pending_stages(), [])
        self.assertEqual(len(ledger.jobs(parent=parent['id'], operation='followup')), 1)
        self.assertEqual(ledger.job_count(active=True), 11, 'The second worker keeps its new-star place')

    def test_preexisting_full_queue_waits_without_exceeding_bound_or_storage_backoff(self):
        with patch('app.discovery.ledger.fresh_search_count', return_value=2):  # filled before new stars kept places
            stages = [self.create() for _ in range(12)]
        self.helper(slots=1)  # Existing hard cap remains twelve.
        self.pending_targets()
        survey.advance(self.manager)
        self.assertEqual(ledger.job_count(active=True), 12)
        self.assertEqual(local_search_count(), 0)
        self.assertNotIn('wait_reason', survey.shared_state())
        self.assertEqual(len(survey.shared_state()['pending']), 8)
        self.complete(stages[0])
        survey.advance(self.manager)
        self.assertEqual(ledger.job_count(active=True), 12)
        self.assertEqual(local_search_count(), 1)


if __name__ == '__main__': unittest.main()
