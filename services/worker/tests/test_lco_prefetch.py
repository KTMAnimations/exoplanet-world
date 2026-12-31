import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Barrier, Event, Lock
import time
import unittest
from unittest.mock import patch

from app.executions import ReductionCancelled
from app.lco import MANIFEST, frame_record, group_runs, import_archive, query, validated_header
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
            time.sleep(.002 * (10 - index))  #complete out of order
            with self.lock:
                self.active -= 1; sessions.remove(id(session)); self.downloaded.append(index)
            return self.data[url]
        progress, messages = [], []
        with patch('app.lco_resources.download_workers', return_value=4), \
             patch('app.lco_resources.overlap_downloads', return_value=True), \
             patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.download_image', side_effect=download):
            import_archive(self.root, lambda percent, message: (progress.append(percent), messages.append(message)), Event())
        self.assertEqual(self.peak, 4)
        self.assertNotEqual(self.downloaded, sorted(self.downloaded))
        self.assertEqual(progress, sorted(progress))
        counts = [int(match[1]) for message in messages if (match := re.fullmatch(r"Downloading LCO FITS (\d+) of 9", message))]
        self.assertGreater(len(counts), 1)
        self.assertEqual(counts, sorted(counts), "Only completed files count, even when downloads finish out of order")
        self.assertEqual(counts[0], 0)
        self.assertEqual(counts[-1], 9)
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
            return validated_header(data, frame)
        parent = Event()
        with patch('app.lco_resources.download_workers', return_value=4), \
             patch('app.lco_resources.overlap_downloads', return_value=True), \
             patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.download_image', side_effect=download), \
             patch('app.lco.validated_header', side_effect=validate):
            with self.assertRaisesRegex(ValueError, 'Bad frame fixture'):
                import_archive(self.root, lambda *_: None, parent)
        self.assertEqual(self.active, 0)
        self.assertFalse(parent.is_set(), 'A failed attempt must not cancel a future retry')
        self.assertFalse((self.root / 'dataset').exists())
        expected = self.data[self.raw[0]['url']]
        self.assertEqual(self.cache.read_verified(self.frames[0], 256 * 1024**2),
                         (expected, hashlib.sha256(expected).hexdigest()))

    def test_retry_keeps_validated_frames_beyond_a_stalled_second_request(self):
        saved, first_attempt = Event(), True
        write = DownloadCache.write

        def record(cache, frame, data, digest):
            write(cache, frame, data, digest)
            if len(cache.verified) == len(self.frames) - 1:
                saved.set()

        def download(session, url, root, cancelled, progress, index, total):
            self.downloaded.append(index)
            if index == 1 and first_attempt:
                self.assertTrue(saved.wait(5))
                raise ValueError("temporary archive failure")
            return self.data[url]

        from app.lco_resources import check_import_space
        with patch('app.lco_resources.download_workers', return_value=2), \
             patch('app.lco_resources.overlap_downloads', return_value=True), \
             patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.download_image', side_effect=download), \
             patch.object(DownloadCache, 'write', record), \
             patch('app.lco_resources.check_import_space', wraps=check_import_space) as budget:
            with self.assertRaisesRegex(ValueError, 'temporary archive failure'):
                import_archive(self.root, lambda *_: None, Event())
            self.assertFalse((self.root / 'dataset').exists())
            self.assertEqual([call.kwargs['downloaded'] for call in budget.call_args_list], list(range(1, 9)))
            for i, frame in enumerate(self.frames):
                self.assertEqual(self.cache.read_verified(frame, 256 * 1024**2) is None, i == 1)
            self.downloaded.clear()
            first_attempt = False
            import_archive(self.root, lambda *_: None, Event())
        self.assertEqual(self.downloaded, [1])
        published = json.loads((self.root / 'dataset/lco-provenance.json').read_text())
        self.assertEqual([item['id'] for item in published['files']], [item['id'] for item in self.frames])
        self.assertEqual(published['resources']['download_bytes'], sum(len(data) for data in self.data.values()))

    def test_progress_coalesces_fast_downloads_and_preserves_retries(self):
        now = 0.
        updates = []

        def download(session, url, root, cancelled, progress, index, total):
            nonlocal now
            if index == 3:
                now += 2
            if index == 5:
                progress(0, "Retrying")
            return self.data[url]

        with patch('app.lco_resources.download_workers', return_value=1), \
             patch('app.lco_prefetch.monotonic', side_effect=lambda: now), \
             patch('app.lco.download_image', side_effect=download), \
             prefetch_images(self.frames, {row['id']: row for row in self.raw}, self.cache,
                             self.root, Event(), lambda _, message: updates.append(message)) as images:
            self.assertEqual(len(list(images)), 9)
        self.assertEqual(updates, [
            "Downloading LCO FITS 0 of 9", "Downloading LCO FITS 1 of 9",
            "Downloading LCO FITS 4 of 9", "Retrying LCO FITS 5 of 9",
            "Downloading LCO FITS 6 of 9", "Downloading LCO FITS 9 of 9",
        ])

    def test_slow_progress_allows_transfers_but_drains_before_retry_cancel_or_exit(self):
        for mode in ("complete", "retry", "cancel", "failed", "interrupted"):
            now = 0.
            entered, copied, release, cancelled = Event(), Event(), Event(), Event()
            updates = []

            def report(_, message):
                if message == "Downloading LCO FITS 2 of 9":
                    entered.set()
                    self.assertTrue(release.wait(5))
                    if mode in ("failed", "interrupted"):
                        raise OSError("progress unavailable")
                updates.append(message)

            def download(session, url, root, stopped, progress, index, total):
                nonlocal now
                if index == 1:
                    now += 3
                if index == 3:
                    copied.set()
                    if mode == "retry":
                        progress(0, "Retrying")
                    if mode == "interrupted":
                        raise ValueError("transfer interrupted")
                return self.data[url]

            def consume():
                with prefetch_images(self.frames, {row['id']: row for row in self.raw}, self.cache,
                                     self.root, cancelled, report) as images:
                    return list(images)

            with self.subTest(mode=mode), patch('app.lco_resources.download_workers', return_value=1), \
                    patch('app.lco_prefetch.monotonic', side_effect=lambda: now), \
                    patch('app.lco.download_image', side_effect=download), ThreadPoolExecutor(max_workers=1) as caller:
                task = caller.submit(consume)
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertTrue(copied.wait(5))
                    self.assertFalse(task.done())
                    self.assertEqual(updates, ["Downloading LCO FITS 0 of 9", "Downloading LCO FITS 1 of 9"])
                    if mode == "cancel":
                        cancelled.set()
                finally:
                    release.set()
                if mode == "cancel":
                    with self.assertRaises(ReductionCancelled):
                        task.result(timeout=5)
                elif mode == "failed":
                    with self.assertRaisesRegex(OSError, "progress unavailable"):
                        task.result(timeout=5)
                elif mode == "interrupted":
                    with self.assertRaisesRegex(ValueError, "transfer interrupted") as caught:
                        task.result(timeout=5)
                    self.assertIsInstance(caught.exception.__cause__, OSError)
                else:
                    self.assertEqual(len(task.result(timeout=5)), 9)
                    self.assertEqual(updates[2], "Downloading LCO FITS 2 of 9")
                    self.assertEqual(updates[-1], "Downloading LCO FITS 9 of 9")
                    if mode == "retry":
                        self.assertEqual(updates[3:5], ["Retrying LCO FITS 3 of 9", "Downloading LCO FITS 4 of 9"])

    def test_progress_error_before_publish_preserves_verified_originals_for_resume(self):
        now = 0.

        def download(session, url, root, cancelled, progress, index, total):
            nonlocal now
            if index == 1:
                now += 3
            return self.data[url]

        def report(_, message):
            if message == "Downloading LCO FITS 2 of 9":
                raise OSError("progress unavailable")

        with patch('app.lco_resources.download_workers', return_value=1), \
             patch('app.lco_prefetch.monotonic', side_effect=lambda: now), \
             patch('app.lco.api_json', return_value={'results': self.raw}), \
             patch('app.lco.download_image', side_effect=download) as fetch:
            with self.assertRaisesRegex(OSError, "progress unavailable"):
                import_archive(self.root, report, Event())
            self.assertFalse((self.root / "dataset").exists())
            retained = [row["url"] for row, frame in zip(self.raw, self.frames) if self.cache.paths(frame)[0].exists()]
            self.assertGreaterEqual(len(retained), 2)
            fetch.reset_mock()
            import_archive(self.root, lambda *_: None, Event())
            self.assertEqual([call.args[1] for call in fetch.call_args_list], [url for url in self.data if url not in retained])
        for frame, row in zip(self.frames, self.raw):
            self.assertEqual((self.root / "dataset/science" / frame["filename"]).read_bytes(), self.data[row["url"]])

    def test_saved_reads_hash_once_and_keep_each_verified_digest_with_its_bytes(self):
        for frame, row in zip(self.frames, self.raw):
            data = self.data[row['url']]
            self.cache.write(frame, data, hashlib.sha256(data).hexdigest())
        #retry hashes every saved file
        self.cache = DownloadCache(self.root, self.manifest)
        original_sha256 = hashlib.sha256
        with patch('app.lco_resources.download_workers', return_value=4), \
             patch('app.lco_resources.overlap_downloads', return_value=True), \
             patch('app.lco.api_json', return_value={'results': self.raw}) as api, \
             patch('app.lco.download_image') as download, \
             patch('app.lco_downloads.hashlib.sha256', wraps=original_sha256) as hashed:
            import_archive(self.root, lambda *_: None, Event())
        api.assert_called_once()
        download.assert_not_called()
        originals = list(self.data.values())
        image_calls = [call for call in hashed.call_args_list if call.args and call.args[0] in originals]
        self.assertEqual(len(image_calls), len(self.frames), 'Hash each saved original exactly once')
        published = json.loads((self.root / 'dataset/lco-provenance.json').read_text())
        for frame, row in zip(published['files'], self.raw):
            self.assertEqual(frame['sha256'], original_sha256(self.data[row['url']]).hexdigest())
            self.assertEqual((self.root / 'dataset' / frame['path']).read_bytes(), self.data[row['url']])

    def test_changed_bytes_bad_sidecar_and_changed_file_identity_cannot_supply_a_digest(self):
        frame = self.frames[0]
        data = self.data[self.raw[0]['url']]
        digest = hashlib.sha256(data).hexdigest()
        for corruption in ('bytes', 'sidecar', 'identity'):
            with self.subTest(corruption=corruption):
                self.cache.write(frame, data, digest)
                image, checksum = self.cache.paths(frame)
                if corruption == 'bytes':
                    image.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
                elif corruption == 'sidecar':
                    checksum.write_text('0' * 64)
                else:
                    with patch('app.lco_downloads.identity', side_effect=[('before',), ('after',)]):
                        self.assertIsNone(self.cache.read_verified(frame, len(data)))
                    continue
                self.assertIsNone(self.cache.read_verified(frame, len(data)))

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
