from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from threading import Barrier, Event, Lock
import time
import unittest
from unittest.mock import patch

from app import archive_downloads
from app.archive_downloads import completed_downloads, import_progress, ordered_downloads
from app.executions import ReductionCancelled


class DownloadTests(unittest.TestCase):
    def test_retry_requires_matching_identity_and_digest_and_bounds_memory(self):
        with patch.dict(archive_downloads._retry_warnings, clear=True), \
                patch.object(archive_downloads, "_warning_limit", 2):
            verified = {"a": ("a", "one"), "b": ("b", "two"), "c": ("c", "three"), "d": ("d", "four")}
            archive_downloads.remember_retry_warnings(verified, {
                "a": (None, "old"), "b": (object(), None), "c": (None, "cloudy")})
            self.assertIsNone(archive_downloads.retry_warning(verified["b"]))
            self.assertEqual(archive_downloads.retry_warning(verified["c"]), "cloudy")
            for miss in (verified["a"], verified["d"], ("new", "three"), ("c", "changed")):
                self.assertIs(archive_downloads.retry_warning(miss), archive_downloads.UNCHECKED)

    def test_import_progress_keeps_first_last_percent_retry_and_heartbeat(self):
        for label in ("Downloading Liverpool FITS", "Downloading NOIRLab FITS", "Checking saved ESO FITS", "Downloading FITS"):
            updates, cancelled = [], Event()
            report = import_progress(lambda percent, msg: updates.append((percent, msg)), cancelled)
            with patch("app.archive_downloads.monotonic", return_value=100.) as clock:
                def frame(index, percent=3):
                    report(percent, f"{label} {index} of 500")

                for index in range(5):
                    frame(index)
                self.assertEqual(updates, [(3, f"{label} {i} of 500") for i in (0, 1)])
                clock.return_value += 1.
                frame(5)
                frame(6)
                frame(42, 4)
                report(4, "Retrying Liverpool FITS 42 of 500")
                frame(43, 4)
                frame(44, 4)
                frame(500, 4)
                self.assertEqual(updates[2:], [(3, f"{label} 5 of 500"), (4, f"{label} 42 of 500"),
                    (4, "Retrying Liverpool FITS 42 of 500"), (4, f"{label} 43 of 500"), (4, f"{label} 500 of 500")])
                cancelled.set()
                with self.assertRaises(ReductionCancelled):
                    frame(45, 4)

    def test_wait_messages_remain_live_and_do_not_block_a_new_stage(self):
        messages = []
        report = import_progress(lambda _, message: messages.append(message), Event())
        wait = "Waiting for another Liverpool import"
        with patch("app.archive_downloads.monotonic", return_value=100.) as clock:
            for _ in range(5):
                report(3, wait)
                clock.return_value += .25
            report(3, "Downloading Liverpool FITS 0 of 5")
            report(3, "Checking saved Liverpool FITS 2 of 5")
        self.assertEqual(messages, [wait, wait, "Downloading Liverpool FITS 0 of 5", "Checking saved Liverpool FITS 2 of 5"])

    def test_completion_order_reuses_only_idle_sessions_and_closes_after_cancel(self):
        cancelled, blocked, stopped = Event(), Event(), Event()
        active, closed = set(), []

        @contextmanager
        def session():
            token = object()
            try:
                yield token
            finally:
                self.assertNotIn(token, active)
                closed.append(token)

        def fetch(index, token, stop):
            self.assertNotIn(token, active)
            active.add(token)
            try:
                if index == 0:
                    blocked.set()
                    self.assertTrue(stop.wait(5))
                    stopped.set()
                else:
                    self.assertTrue(blocked.wait(3))
                return index
            finally:
                active.remove(token)

        with ThreadPoolExecutor(max_workers=2) as pool, patch('app.archive_downloads.download_workers', return_value=2):
            with self.assertRaises(ReductionCancelled):
                with completed_downloads(10, fetch, session, cancelled, pool) as images:
                    self.assertEqual([next(images) for _ in range(4)], [(i, i) for i in range(1, 5)])
                    cancelled.set()
                    next(images)
            self.assertTrue(stopped.is_set())
            self.assertEqual(len(set(closed)), 2)
            self.assertTrue(pool.submit(lambda: True).result(timeout=2))

    def test_failed_import_leaves_other_sessions_and_pool_available(self):
        def failed(*args):
            raise ValueError("invalid frame")

        with ThreadPoolExecutor(max_workers=2) as pool, patch('app.archive_downloads.download_workers', return_value=2):
            with completed_downloads(3, lambda i, *_: i, nullcontext, Event(), pool) as other:
                first = next(other)
                with self.assertRaisesRegex(ValueError, "invalid frame"):
                    with completed_downloads(4, failed, nullcontext, Event(), pool) as images:
                        next(images)
                self.assertCountEqual([first, *other], [(i, i) for i in range(3)])

    def test_first_admission_order_bound_and_session_isolation(self):
        active = set()
        finished, opened, closed = [], [], []
        gate, lock = Barrier(4), Lock()

        @contextmanager
        def session():
            token = object()
            opened.append(token)
            try:
                yield token
            finally:
                with lock:
                    self.assertNotIn(token, active)
                closed.append(token)

        def fetch(index, token, stopped):
            with lock:
                self.assertNotIn(token, active)
                active.add(token)
            if 1 <= index <= 4:
                gate.wait(3)
            time.sleep((9 - index) * .002)
            with lock:
                active.remove(token)
                finished.append(index)
            return bytes([index])

        with patch('app.archive_downloads.download_workers', return_value=4):
            with ordered_downloads(9, fetch, session, Event()) as images:
                self.assertEqual(next(images), b'\0')
                self.assertEqual(finished, [0])
                self.assertEqual(len(opened), 1)
                self.assertEqual(list(images), [bytes([i]) for i in range(1, 9)])
        self.assertEqual(len(opened), 4)
        self.assertCountEqual(opened, closed)
        self.assertNotEqual(finished, list(range(9)))

    def test_conversion_pipeline_uses_only_one_spare_buffer_after_admission(self):
        for count, overlap, slots in [(1, True, 1), (2, True, 1), (4, True, 3), (11, False, 4), (11, True, 5)]:
            opened, started, closed = [], [], []
            gate = Barrier(slots)

            @contextmanager
            def session():
                token = object()
                opened.append(token)
                try:
                    yield token
                finally:
                    closed.append(token)

            def fetch(index, token, stopped):
                started.append(index)
                if 1 <= index <= slots:
                    gate.wait(5)
                return index

            with self.subTest(count=count, overlap=overlap), patch("app.archive_downloads.download_workers", return_value=4), \
                    patch("app.archive_downloads.overlap_downloads", return_value=overlap), \
                    completed_downloads(count, fetch, session, Event(), check_first=True, pipeline=True) as images:
                self.assertEqual(next(images), (0, 0))
                self.assertEqual(started, [0])
                self.assertEqual(len(opened), 1)
                if count > 1:
                    result = next(images)
                    self.assertCountEqual(started, range(slots + 1))
                    self.assertCountEqual([result, *images], [(i, i) for i in range(1, count)])
            self.assertEqual(len(opened), slots)
            self.assertCountEqual(opened, closed)

    def test_extra_conversion_buffers_require_memory_after_first_frame(self):
        gib = archive_downloads.lco_resources.GIB
        for memory, expected in ((None, 1), (3*gib, 3), (4*gib, 4), (5*gib, 5), (6*gib-1, 5),
                                 (6*gib, 6), (7*gib, 7), (20*gib, 7)):
            opened = []

            def session():
                opened.append(object())
                return nullcontext(opened[-1])

            with self.subTest(memory=memory), patch("app.lco_resources.available_memory", return_value=memory) as available, \
                    completed_downloads(20, lambda i, *_: i, session, Event(),
                                        check_first=True, pipeline=True, extra_buffers=2) as images:
                self.assertEqual(next(images), (0, 0))
                available.assert_not_called()
                self.assertEqual(len(opened), 1)
                self.assertCountEqual(images, [(i, i) for i in range(1, 20)])
                self.assertEqual(len(opened), expected)

    def test_admitted_downloads_bound_sessions_and_held_frames_behind_a_slow_second_file(self):
        import weakref
        for overlap in (False, True):
            active, opened, closed, live = set(), [], [], weakref.WeakSet()
            lock, gate = Lock(), Barrier(4)
            release, refill = Event(), Event()

            class Frame:
                pass

            @contextmanager
            def session():
                token = object()
                opened.append(token)
                try:
                    yield token
                finally:
                    self.assertNotIn(token, active)
                    closed.append(token)

            def fetch(index, token, stopped):
                with lock:
                    self.assertNotIn(token, active)
                    active.add(token)
                    frame = Frame()
                    live.add(frame)
                    self.assertLessEqual(len(live), 4 + int(overlap))
                try:
                    if 1 <= index <= 4:
                        gate.wait(3)
                    if index == 1:
                        self.assertTrue(release.wait(5))
                    if index == 5:
                        refill.set()
                    return frame
                finally:
                    with lock:
                        active.remove(token)

            with patch("app.archive_downloads.download_workers", return_value=4), \
                    patch("app.archive_downloads.overlap_downloads", return_value=overlap):
                with completed_downloads(12, fetch, session, Event(), check_first=True) as images:
                    self.assertEqual(next(images)[0], 0)
                    self.assertEqual(len(opened), 1)
                    seen = [next(images)[0]]
                    self.assertEqual(refill.wait(.2), overlap)
                    seen.extend(next(images)[0] for _ in range(9))
                    release.set()
                    self.assertCountEqual(seen, range(2, 12))
                    self.assertEqual(next(images)[0], 1)
                    self.assertEqual(list(images), [])
            self.assertEqual(len(opened), 4)
            self.assertCountEqual(opened, closed)
            self.assertFalse(live)

    def test_admission_or_cancellation_never_launches_additional_transfers(self):
        for cancel in (False, True):
            calls, cancelled = [], Event()
            with self.assertRaisesRegex(ReductionCancelled if cancel else ValueError, "cancelled|invalid"):
                with completed_downloads(10, lambda i, *_: calls.append(i), nullcontext, cancelled, check_first=True) as images:
                    self.assertEqual(next(images)[0], 0)
                    if not cancel:
                        raise ValueError("invalid first frame")
                    cancelled.set()
                    next(images)
            self.assertEqual(calls, [0])

    def test_validation_error_aborts_and_drains_before_sessions_close(self):
        stopped_tasks = []
        ready = Barrier(4)

        @contextmanager
        def session():
            yield object()

        def fetch(index, token, stopped):
            if index == 0:
                return index
            if index <= 4:
                ready.wait(3)
            if index == 1:
                return index
            self.assertTrue(stopped.wait(3))
            stopped_tasks.append(index)
            return index

        with patch('app.archive_downloads.download_workers', return_value=4):
            with self.assertRaisesRegex(ValueError, 'invalid FITS'):
                with ordered_downloads(9, fetch, session, Event()) as images:
                    self.assertEqual(next(images), 0)
                    self.assertEqual(next(images), 1)
                    raise ValueError('invalid FITS')
        self.assertTrue({2, 3, 4}.issubset(stopped_tasks))
        self.assertTrue(set(stopped_tasks) <= {2, 3, 4, 5})

    def test_refills_during_validation_only_with_spare_memory(self):
        for overlap in (True, False):
            started = Event()

            def fetch(index, session, stopped):
                if index == 3:
                    started.set()
                return index

            with patch("app.archive_downloads.download_workers", return_value=2), \
                    patch("app.archive_downloads.overlap_downloads", return_value=overlap):
                with ordered_downloads(5, fetch, nullcontext, Event()) as images:
                    self.assertEqual(next(images), 0)
                    self.assertEqual(next(images), 1)
                    self.assertEqual(started.wait(.2), overlap)
                    self.assertEqual(list(images), [2, 3, 4])

    def test_cancelled_first_download_never_calls_network(self):
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(ReductionCancelled):
            with ordered_downloads(3, lambda *_: self.fail('download after cancellation'),
                                   nullcontext, cancelled) as images:
                next(images)
