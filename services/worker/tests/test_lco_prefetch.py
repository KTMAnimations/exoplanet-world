import hashlib
import json
from pathlib import Path
import tempfile
from threading import Barrier, Event, Lock
import time
import unittest
from unittest.mock import patch

from app.executions import ReductionCancelled
from app.lco import MANIFEST, frame_record, group_runs, import_archive, query, validate_image
from app.lco_downloads import DownloadCache
from app.lco_prefetch import prefetch_images
from test_lco import raw_frame, image_data


class PrefetchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        search = query('HAT-P-32')
        self.raw = [raw_frame(index) for index in range(1, 10)]
        self.frames = [frame_record(row, search) for row in self.raw]
        self.manifest = {**group_runs(self.frames)[0], 'query': search}
        (self.root / MANIFEST).write_text(json.dumps(self.manifest))
        self.data = {row['url']: image_data(frame) for row, frame in zip(self.raw, self.frames)}
        self.cache = DownloadCache(self.root, self.manifest)
        self.active = self.peak = 0
        self.lock = Lock()
        self.downloaded = []
        overlap = patch('app.lco_resources.overlap_downloads', return_value=False)
        overlap.start()
        self.addCleanup(overlap.stop)

    def test_bounded_prefetch_overlaps_but_publishes_original_bytes_in_original_order(self):
        gate = Barrier(4)
        sessions = set()
        def download(session, url, root, cancelled, progress, index, total):
            with self.lock:
                self.assertNotIn(id(session), sessions, 'A requests Session cannot be used concurrently')
                sessions.add(id(session))
                self.active += 1; self.peak = max(self.peak, self.active)
            if 1 <= index <= 4:
                gate.wait(timeout=5)
            time.sleep(.002 * (10 - index))  # Complete out of order.
            with self.lock:
                self.active -= 1; sessions.remove(id(session)); self.downloaded.append(index)
            return self.data[url]
        progress = []
        with patch('app.lco_resources.download_workers', return_value=4), \
             patch('app.lco_resources.overlap_downloads', return_value=True), \
             patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.download_image', side_effect=download):
            import_archive(self.root, lambda percent, message: progress.append(percent), Event())
        self.assertEqual(self.peak, 4)
        self.assertNotEqual(self.downloaded, sorted(self.downloaded))
        self.assertEqual(progress, sorted(progress))
        published = json.loads((self.root / 'dataset/lco-provenance.json').read_text())
        self.assertEqual([frame['id'] for frame in published['files']], [frame['id'] for frame in self.frames])
        for frame, row in zip(published['files'], self.raw):
            data = (self.root / 'dataset' / frame['path']).read_bytes()
            self.assertEqual(data, self.data[row['url']])
            self.assertEqual(hashlib.sha256(data).hexdigest(), frame['sha256'])

    def test_consumer_failure_cancels_prefetch_before_returning_and_keeps_verified_first_file(self):
        gate = Barrier(4)
        def download(session, url, root, cancelled, progress, index, total):
            if index:
                with self.lock: self.active += 1
                try:
                    if index <= 4:
                        gate.wait(timeout=5)
                    if index != 1:
                        self.assertTrue(cancelled.wait(5), 'Failure must stop in-flight downloads')
                        raise ReductionCancelled()
                finally:
                    with self.lock: self.active -= 1
            return self.data[url]
        def validate(data, frame):
            if frame['id'] == self.frames[1]['id']:
                raise ValueError('Bad frame fixture')
            return validate_image(data, frame)
        parent = Event()
        with patch('app.lco_resources.download_workers', return_value=4), \
             patch('app.lco_resources.overlap_downloads', return_value=True), \
             patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.download_image', side_effect=download), \
             patch('app.lco.validate_image', side_effect=validate):
            with self.assertRaisesRegex(ValueError, 'Bad frame fixture'):
                import_archive(self.root, lambda *_: None, parent)
        self.assertEqual(self.active, 0)
        self.assertFalse(parent.is_set(), 'A failed attempt must not cancel a future retry')
        self.assertFalse((self.root / 'dataset').exists())
        self.assertEqual(self.cache.read(self.frames[0], 256 * 1024**2), self.data[self.raw[0]['url']])

    def test_window_does_not_grow_while_consumer_is_slow_and_cancellation_closes_it(self):
        for overlap in (False, True):
            self.downloaded = []
            expected = 6 if overlap else 5
            filled, parent = Event(), Event()
            def download(session, url, root, cancelled, progress, index, total):
                with self.lock:
                    self.downloaded.append(index)
                    if len(self.downloaded) == expected:
                        filled.set()
                return self.data[url]
            with self.subTest(overlap=overlap), \
                 patch('app.lco_resources.download_workers', return_value=4), \
                 patch('app.lco_resources.overlap_downloads', return_value=overlap), \
                 patch('app.lco.download_image', side_effect=download):
                with prefetch_images(self.frames, {row['id']: row for row in self.raw}, self.cache,
                                     self.root, parent, lambda *_: None) as results:
                    next(results)
                    self.assertEqual(self.downloaded, [0], 'Admission must finish before prefetch starts')
                    next(results)
                    self.assertTrue(filled.wait(5), 'The bounded download window did not fill')
                    self.assertEqual(sorted(self.downloaded), list(range(expected)))
                    parent.set()
                    with self.assertRaises(ReductionCancelled):
                        next(results)

    def test_duplicate_filenames_rejected_before_any_download(self):
        manifest = {**self.manifest, 'files': [self.frames[0], self.frames[0]]}
        with self.assertRaisesRegex(ValueError, 'duplicate filenames'):
            DownloadCache(self.root, manifest)


if __name__ == '__main__':
    unittest.main()
