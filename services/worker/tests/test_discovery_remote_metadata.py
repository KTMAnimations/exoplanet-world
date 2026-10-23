"""Server archive resolution stays outside the poll lock and within its attempt."""
import copy
import os
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.discovery import archive, remote, remote_bundle, survey
from app.discovery.manager import DiscoveryManager, SHARED_OWNER
from app.discovery.remote_api import Poll, router


class RemoteMetadataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': self.temp.name}))
        self.enterContext(patch.object(archive, 'request_bytes', side_effect=AssertionError('Unexpected HTTP')))
        self.enterContext(patch.object(remote_bundle, 'compatible_protocol', return_value=True))
        self.manager = DiscoveryManager()
        self.manager._legacy_reused = True
        self.addCleanup(self.manager.stop)
        self.owner, self.device = str(uuid4()), str(uuid4())
        survey.control(self.manager, self.owner, 'start')
        remote.control(self.owner, self.device, True)
        self.product = {'target_name': '123', 'sequence_number': 1, 'provenance_name': 'SPOC',
                        'dataURL': 'mast:TESS/product/fixture_s1_lc.fits', 't_exptime': 120}
        self.job = self.manager.create(SHARED_OWNER, {
            'targets': ['123'], 'sectors': [1], 'source': 'auto', 'shared': True, 'survey': True,
            'products': [self.product], 'period_min': .5, 'period_max': 15, 'trend_days': 2, 'mask_known': False})
        self.job_path = self.manager.directory(SHARED_OWNER, self.job['id']) / 'job.json'
        self.star = {'radius': 1.1, 'mass': 1., 'teff': 5700.}
        archive.atomic_json(archive.root() / 'metadata' / 'stars' / '123.json',
                            {'schema': 2, 'star': self.star, 'checked_at': time.time()})
        with patch.object(archive, 'host_products', return_value=[self.product]), \
             patch.object(archive, 'star_details', return_value={'123': self.star}):
            self.snapshot = archive.host_products_snapshot('123', 'auto', include_stars=True)
        app = FastAPI()
        app.include_router(router(self.manager))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def payload(self, **extra):
        return Poll(protocol={'test': 'metadata'}, platform='linux', name='Metadata test computer', **extra)

    def poll(self, **extra):
        response = self.client.post(f'/computers/{self.device}/poll', params={'owner': self.owner},
                                    json=self.payload(**extra).model_dump())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def blocked_poll(self, mutation=None):
        entered, release = Event(), Event()
        responses, errors = [], []

        def resolve(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('Metadata resolver was not released')
            return copy.deepcopy(self.snapshot)

        def poll():
            try:
                responses.append(self.poll())
            except BaseException as exc:
                errors.append(exc)

        with patch.object(archive, 'host_products_snapshot', side_effect=resolve) as fetch:
            thread = Thread(target=poll)
            thread.start()
            try:
                self.assertTrue(entered.wait(3), 'Poll did not start metadata resolution')
                acquired = self.manager.lock.acquire(timeout=.5)
                self.assertTrue(acquired, 'Archive resolution held the manager lock')
                try:
                    current = self.manager.read(SHARED_OWNER, self.job['id'])
                    original_attempt = current['remote_execution']['attempt']
                    if mutation:
                        mutation(current)
                    preserved = self.job_path.read_bytes() if self.job_path.exists() else None
                finally:
                    self.manager.lock.release()
            finally:
                release.set()
                thread.join(5)
            self.assertFalse(thread.is_alive(), 'Poll did not finish after archive resolution')
            if errors:
                raise errors[0]
            fetch.assert_called_once_with('123', 'auto', include_stars=True)
        return responses[0], original_attempt, preserved

    def test_poll_releases_lock_during_fetch_and_persists_same_attempt(self):
        response, attempt, _ = self.blocked_poll()
        self.assertTrue(response['run'])
        self.assertEqual(response['assignment']['attempt'], attempt)
        self.assertEqual(response['assignment']['job']['archive_metadata'], {'123': self.snapshot})
        self.assertEqual(archive.snapshot_star_details(self.snapshot, '123', 'auto'), self.star)
        stored = self.manager.read(SHARED_OWNER, self.job['id'])
        self.assertEqual(stored['remote_execution']['attempt'], attempt)
        self.assertEqual(stored['archive_metadata'], {'123': self.snapshot})
        with patch.object(archive, 'host_products_snapshot', side_effect=AssertionError('Refetched saved metadata')):
            repeated = self.poll()
        self.assertEqual(repeated['assignment']['attempt'], attempt)
        self.assertEqual(repeated['assignment']['job']['archive_metadata'], {'123': self.snapshot})

    def test_active_heartbeat_never_fetches_even_without_metadata(self):
        with self.manager.lock:
            claimed = remote.poll(self.manager, self.owner, self.device, self.payload())['assignment']
        self.assertNotIn('archive_metadata', claimed['job'])
        with patch.object(archive, 'host_products_snapshot', side_effect=AssertionError('Heartbeat fetched metadata')):
            response = self.poll(job=self.job['id'], attempt=claimed['attempt'], progress=42)
        self.assertTrue(response['run'])
        self.assertEqual(response['assignment']['attempt'], claimed['attempt'])
        self.assertEqual(response['assignment']['job']['progress'], 42)

    def test_first_valid_snapshot_wins_when_an_older_poll_finishes_late(self):
        second_product = {**self.product, 'sequence_number': 2,
                          'dataURL': 'mast:TESS/product/fixture_s2_lc.fits'}
        with patch.object(archive, 'host_products', return_value=[self.product, second_product]), \
             patch.object(archive, 'star_details', return_value={'123': self.star}):
            first_published = archive.host_products_snapshot('123', 'auto', include_stars=True)
        self.assertIsNotNone(archive.snapshot_host_products(first_published, '123', 'auto'))
        self.assertNotEqual(first_published, self.snapshot)

        def retry_finishes_first(current):
            # A retry has published its valid snapshot and the helper has begun
            # work while the original request is still resolving metadata.
            current.update(archive_metadata={'123': first_published}, progress=42, message='Searching')
            archive.atomic_json(self.job_path, current)

        response, attempt, preserved = self.blocked_poll(retry_finishes_first)
        self.assertTrue(response['run'])
        self.assertEqual(response['assignment']['attempt'], attempt)
        self.assertEqual(response['assignment']['job']['archive_metadata'], {'123': first_published})
        self.assertEqual(response['assignment']['job']['progress'], 42)
        self.assertEqual(self.job_path.read_bytes(), preserved, 'Late resolution changed active provenance')

    def assert_rejected_mutation(self, mutate):
        def mutation(current):
            mutate(current)
            archive.atomic_json(self.job_path, current)
        response, _, preserved = self.blocked_poll(mutation)
        self.assertFalse(response['run'])
        self.assertIsNone(response['assignment'])
        self.assertEqual(self.job_path.read_bytes(), preserved, 'Stale resolution overwrote current evidence')

    def test_superseded_attempt_cannot_write_metadata_or_start(self):
        self.assert_rejected_mutation(lambda current: current['remote_execution'].update(attempt=str(uuid4())))

    def test_expired_attempt_cannot_write_metadata_or_start(self):
        self.assert_rejected_mutation(lambda current: current['remote_execution'].update(expires_at=time.time()-1))

    def test_cancelled_job_cannot_write_metadata_or_start(self):
        self.assert_rejected_mutation(lambda current: current.update(state='cancelled'))

    def test_missing_job_cannot_be_recreated_by_late_resolution(self):
        response, _, _ = self.blocked_poll(lambda current: self.job_path.unlink())
        self.assertFalse(response['run'])
        self.assertIsNone(response['assignment'])
        self.assertFalse(self.job_path.exists())

    def test_pause_during_resolution_retains_metadata_without_starting(self):
        response, attempt, _ = self.blocked_poll(lambda current: survey.control(self.manager, self.owner, 'pause'))
        self.assertFalse(response['run'])
        self.assertFalse(survey.enabled())
        self.assertEqual(response['assignment']['attempt'], attempt)
        self.assertEqual(response['assignment']['job']['archive_metadata'], {'123': self.snapshot})

    def test_shutdown_during_resolution_cannot_start_work(self):
        response, _, _ = self.blocked_poll(lambda current: self.manager.stopping.set())
        self.assertFalse(response['run'])

    def test_archive_failure_retains_normal_local_fallback(self):
        with patch.object(archive, 'host_products_snapshot', side_effect=archive.ArchiveError('Fixture unavailable')), \
             self.assertLogs('root', level='ERROR'):
            response = self.poll()
        self.assertTrue(response['run'])
        self.assertEqual(response['assignment']['job']['archive_metadata'], {})
        self.assertEqual(response['assignment']['job']['products'], [self.product])


if __name__ == '__main__':
    unittest.main()
