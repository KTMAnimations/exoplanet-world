"""Retired Second look automation keeps evidence without admitting more work."""
import json
import time
from unittest.mock import patch

from app.discovery import investigations, second_look, survey
from app.discovery.archive import atomic_json
from app.discovery.manager import SHARED_OWNER, DiscoveryManager
import test_second_look as fixture


class RetiredAutomationTests(fixture.Fixture):
    def seed(self, manager, automatic=True):
        item, raw = second_look.get(self.owner, self.items()[0]['id'])
        return investigations.create_seeded(manager, SHARED_OWNER, second_look.seed(item, raw), automatic=automatic,
            selection={'policy': 'second-look-autonomy-1', 'signal_id': item['id']} if automatic else None)

    def test_pending_automatic_cases_stop_without_deleting_their_records(self):
        manager = DiscoveryManager()
        survey.control(manager, SHARED_OWNER, 'start')
        record = self.seed(manager)
        self.assertNotIn(record['id'], investigations.queue_positions())
        with patch.object(manager, 'create') as create:
            self.assertFalse(investigations.maintain(manager))
        create.assert_not_called()
        saved = investigations.read(self.owner, record['id'])
        self.assertEqual(saved['state'], 'needs_followup')
        self.assertEqual(saved['message'], 'Automatic review discontinued.')
        self.assertEqual(saved['catalog_candidate'], record['catalog_candidate'])
        self.assertFalse(saved.get('job_id'))
        self.assertEqual(investigations.public_record(manager, self.owner, saved, detail=True)['id'], record['id'])
        # A worker restart must not restore the retired admission.
        self.assertFalse(investigations.maintain(DiscoveryManager()))

    def test_finished_attempts_keep_reports_without_retry_or_version_reassessment(self):
        manager = DiscoveryManager()
        survey.control(manager, SHARED_OWNER, 'start')
        record = self.seed(manager, automatic=False)
        self.assertTrue(investigations.maintain(manager))
        saved = investigations.read(SHARED_OWNER, record['id'])
        job = manager.read(SHARED_OWNER, saved['job_id'])
        directory = manager.directory(SHARED_OWNER, job['id'])
        report = {'state': 'needs_followup', 'retryable': True, 'retry_kind': 'catalog', 'issue': 'Catalog unavailable'}
        atomic_json(directory / 'investigation.json', report)
        atomic_json(directory / 'job.json', {**job, 'state': 'complete'})
        # An existing automatic case can finish, but cannot start another attempt.
        saved.update(automatic=True, pipeline_version=0)
        atomic_json(investigations.path_for(SHARED_OWNER, saved['id']), saved)
        with patch.object(manager, 'create') as create:
            self.assertFalse(investigations.maintain(manager))
            self.assertFalse(investigations.maintain(manager))
        create.assert_not_called()
        saved = investigations.read(SHARED_OWNER, saved['id'])
        self.assertEqual(saved['state'], 'needs_followup')
        self.assertEqual(saved['attempts'], 1)
        self.assertEqual([attempt['job_id'] for attempt in saved['history']], [job['id']])
        self.assertEqual(json.loads((directory / 'investigation.json').read_text()), report)

    def test_explicit_retry_can_resume_a_saved_case_as_requested_work(self):
        manager = DiscoveryManager()
        survey.control(manager, SHARED_OWNER, 'start')
        record = self.seed(manager)
        investigations.maintain(manager)
        saved = investigations.read(SHARED_OWNER, record['id'])
        saved['updated_at'] = time.time() - 61
        atomic_json(investigations.path_for(SHARED_OWNER, saved['id']), saved)
        resumed = investigations.retry(manager, self.owner, record['id'])
        self.assertFalse(resumed['automatic'])
        self.assertTrue(investigations.maintain(manager))
        self.assertTrue(investigations.read(SHARED_OWNER, record['id'])['job_id'])

    def test_manually_requested_catalog_cases_still_run(self):
        manager = DiscoveryManager()
        survey.control(manager, SHARED_OWNER, 'start')
        record = self.seed(manager, automatic=False)
        self.assertTrue(investigations.maintain(manager))
        saved = investigations.read(SHARED_OWNER, record['id'])
        self.assertTrue(saved['job_id'])
        self.assertFalse(saved['automatic'])
