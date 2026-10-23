"""Investigation promotion retains science while yielding the shared queue."""
import copy
import hashlib
from pathlib import Path
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from app.discovery import investigations as inv
import test_investigations as fixtures


class InvestigationScheduling(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.InvestigationTests(methodName='runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.manager = self.fixture.manager

    def test_all_candidates_share_one_parse_and_keep_identical_source_identity(self):
        result = copy.deepcopy(self.fixture.result)
        result['candidates'] = [{**self.fixture.candidate, 'rank': rank,
            'vetting': {'status': 'clear' if rank % 2 else 'concern', 'checks': []}}
            for rank in range(1, 7)]
        job = self.fixture.seed(result=result)
        path = self.manager.directory(job['owner'], job['id']) / 'result-123.json'
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        read_bytes, reads = Path.read_bytes, []
        def read(item):
            if item == path: reads.append(item)
            return read_bytes(item)
        with patch.object(Path, 'read_bytes', read):
            inv.scan_completed(self.manager)
        self.assertEqual(len(reads), 1)
        records = inv.visible(job['owner'])
        self.assertEqual({r['rank'] for r in records}, {1, 3, 5})
        self.assertTrue(all(r['source_hash'] == digest and r['source_job'] == job['id'] for r in records))

    def test_slow_history_scan_yields_and_resumes_without_skipping_searches(self):
        jobs = [self.fixture.seed() for _ in range(3)]
        clock, visited = [0.], []
        original = inv.source_result
        def slow(*args):
            visited.append(args[2])
            clock[0] += .3
            return original(*args)
        def queue_available():
            acquired = self.manager.lock.acquire(timeout=.1)
            if acquired: self.manager.lock.release()
            return acquired
        with patch.object(inv.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(inv, 'source_result', side_effect=slow), ThreadPoolExecutor(1) as foreground:
            for count in range(1, 4):
                inv.scan_completed(self.manager)
                self.assertEqual(len(visited), count, 'A history batch exceeded its time allowance')
                # Other work can use the queue between bounded batches.
                self.assertTrue(foreground.submit(queue_available).result(1))
        self.assertEqual(set(visited), {job['id'] for job in jobs})
        self.assertEqual(len(inv.visible(jobs[0]['owner'])), 3)


if __name__ == '__main__': unittest.main()
