import json
import os
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

from app.discovery import archive


class StellarCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {'EXORELAY_WORK_ROOT': self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.metadata = Path(self.tmp.name) / 'discovery' / 'metadata'

    def test_batch_failure_blocks_individual_requests_until_expiry(self):
        now = time.time()
        with patch.object(archive.time, 'time', return_value=now), patch.object(archive, 'mast', side_effect=archive.ArchiveError('offline')) as fetch:
            with self.assertRaises(archive.ArchiveError):
                archive.star_details(['123', '124'])
            with self.assertRaises(archive.ArchiveError):
                archive.star_details(['125'])
            fetch.assert_called_once()
        state = json.loads((self.metadata / 'tic-service.json').read_text())
        self.assertEqual(state['retry_at'], now + 1800)
        self.assertEqual(list((self.metadata / 'stars').iterdir()), [])
        with patch.object(archive.time, 'time', return_value=now + 1799), patch.object(archive, 'mast') as fetch:
            with self.assertRaises(archive.ArchiveError):
                archive.star_details(['124'])
            fetch.assert_not_called()
        with patch.object(archive.time, 'time', return_value=now + 1800), patch.object(archive, 'mast', return_value={'data': [{'ID': '124', 'rad': .6}]}) as fetch:
            self.assertEqual(archive.star_details(['124'])['124']['radius'], .6)
            fetch.assert_called_once()
        self.assertEqual(json.loads((self.metadata / 'tic-service.json').read_text())['status'], 'checked')
        self.assertFalse((self.metadata / 'stars' / '123.json').exists())

    def test_explicit_retry_can_recover_outage_without_waiting_for_old_backoff(self):
        now = time.time()
        with patch.object(archive.time, 'time', return_value=now), patch.object(archive, 'mast', side_effect=archive.ArchiveError('offline')):
            with self.assertRaises(archive.ArchiveError):
                archive.star_details(['123'])
        with patch.object(archive.time, 'time', return_value=now + 61), archive.retry_failed_catalogs(), \
             patch.object(archive, 'mast', return_value={'data': [{'ID': '123', 'rad': .6}]}) as fetch:
            self.assertEqual(archive.star_details(['123'])['123']['radius'], .6)
            self.assertEqual(archive.star_details(['123'])['123']['radius'], .6)
            fetch.assert_called_once()

    def test_missing_lookup_failure_preserves_valid_cached_stars_and_timestamp(self):
        cached = self.metadata / 'stars' / '123.json'
        archive.atomic_json(cached, {'schema': 2, 'checked_at': time.time() - 60, 'star': {'radius': .5}})
        original = cached.read_bytes()
        with patch.object(archive, 'mast', side_effect=archive.ArchiveError('offline')) as fetch:
            self.assertEqual(archive.star_details(['123', '124']), {'123': {'radius': .5}})
            self.assertEqual(archive.star_details(['123']), {'123': {'radius': .5}})
            self.assertEqual(archive.star_details(['123', '125']), {'123': {'radius': .5}})
            fetch.assert_called_once()
        self.assertEqual(cached.read_bytes(), original)
        self.assertFalse((cached.parent / '124.json').exists())
        self.assertFalse((cached.parent / '125.json').exists())

    def test_later_batch_failure_retains_successful_rows(self):
        ids = [str(number) for number in range(1, 102)]
        rows = [{'ID': target, 'rad': .8} for target in ids[:100]]
        with patch.object(archive, 'mast', side_effect=[{'data': rows}, archive.ArchiveError('offline')]) as fetch:
            stars = archive.star_details(ids)
            self.assertEqual(set(stars), set(ids[:100]))
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(len(archive.star_details(ids)), 100)
            self.assertEqual(fetch.call_count, 2)
        self.assertFalse((self.metadata / 'stars' / '101.json').exists())

    def test_concurrent_missing_lookup_rechecks_cache_inside_shared_lock(self):
        from concurrent.futures import ThreadPoolExecutor
        entered, second_started, release = Event(), Event(), Event()
        def lookup(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('Test did not release the stellar lookup')
            return {'data': [{'ID': '123', 'rad': .5}, {'ID': '124', 'rad': .6}]}
        def second():
            second_started.set()
            return archive.star_details(['124'])
        with patch.object(archive, 'mast', side_effect=lookup) as fetch, ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(archive.star_details, ['123', '124'])
            try:
                self.assertTrue(entered.wait(5))
                other = pool.submit(second)
                self.assertTrue(second_started.wait(5))
            finally:
                release.set()
            self.assertEqual(first.result()['123']['radius'], .5)
            self.assertEqual(other.result()['124']['radius'], .6)
            fetch.assert_called_once()


if __name__ == '__main__':
    unittest.main()
