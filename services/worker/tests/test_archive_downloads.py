from contextlib import contextmanager, nullcontext
from threading import Barrier, Event, Lock
import time
import unittest
from unittest.mock import patch

from app.archive_downloads import ordered_downloads
from app.executions import ReductionCancelled


class DownloadTests(unittest.TestCase):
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
