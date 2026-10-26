"""Investigation promotion retains science while yielding the shared queue."""
import copy
import hashlib
from pathlib import Path
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import numpy as np

from app.discovery import investigations as inv
import test_investigations as fixtures


class InvestigationScheduling(unittest.TestCase):
    def test_details_dependency_does_not_block_an_investigation_with_ready_photons(self):
        from app.discovery import survey
        from app.discovery.archive import atomic_json
        from app.discovery.manager import SHARED_OWNER
        from app.discovery.retention import DetailsPending
        first, second = self.fixture.seed(), self.fixture.seed()
        waiting = inv.create(self.manager, SHARED_OWNER, first['id'], '123', 1, automatic=True)
        ready = inv.create(self.manager, SHARED_OWNER, second['id'], '123', 1, automatic=True)
        waiting['priority'] = {'covariance_alert': True, 'review_score': 100.}
        atomic_json(inv.path_for(SHARED_OWNER, waiting['id']), waiting)
        survey.control(self.manager, SHARED_OWNER, 'start')
        create = self.manager.create
        def dependency(owner, request):
            if request.get('operation') == 'investigate' and request.get('source_job') == first['id']:
                raise DetailsPending('Details rebuilding')
            return create(owner, request)
        with patch.object(self.manager, 'create', side_effect=dependency), self.assertLogs(level='WARNING'):
            self.assertTrue(inv.maintain(self.manager))
        self.assertEqual(inv.read(SHARED_OWNER, waiting['id'])['pause_reason'], 'queue')
        self.assertIsNotNone(inv.read(SHARED_OWNER, ready['id'])['job_id'])

    def test_covariance_duplicate_fits_route_once_but_aliases_and_other_phases_remain(self):
        from app.discovery.covariance.policy import VERSION
        result = copy.deepcopy(self.fixture.result)
        base = {**self.fixture.candidate, 'covariance_review': {'version': VERSION, 'origin': 'covariance',
                  'alert': True, 'source_sectors': [1]}, 'vetting': {'status': 'not_evaluated'}}
        result['candidates'] = [{**base, 'rank': 1, 'epoch_btjd': 1400.},
                                 {**base, 'rank': 2, 'epoch_btjd': 1400.00001},
                                 {**base, 'rank': 3, 'period_days': 1.5},
                                 {**base, 'rank': 4, 'epoch_btjd': 1401.},
                                 {**base, 'rank': 5, 'analysis_lane': 'baseline', 'vetting': {'status': 'concern'},
                                  'covariance_review': {**base['covariance_review'], 'origin': 'native'}}]
        job = self.fixture.seed(result=result)
        directory = self.manager.directory(job['owner'], job['id'])
        np.savetxt(directory / 'curve-123.csv', np.arange(1390, 1420, .01)[:, None],
                   header='time_btjd', comments='', delimiter=',')
        candidates = inv.automatic_candidates(directory, result)
        self.assertEqual([(c['rank'], c.get('_related_ranks')) for c in candidates],
                         [(1, [1, 2, 5]), (3, [3]), (4, [4])])
        self.assertTrue(all('_related_ranks' not in c for c in result['candidates']))
        inv.scan_completed(self.manager)
        records = inv.visible(job['owner'])
        self.assertEqual({r['rank'] for r in records}, {1, 3, 4})
        self.assertEqual(next(r for r in records if r['rank'] == 1)['related_ranks'], [1, 2, 5])
        result['candidates'][-1]['vetting'] = {'status': 'clear'}
        grouped = inv.automatic_candidates(directory, result)
        self.assertEqual(grouped[0]['rank'], 5, 'Choose one complete assessment, without combining its checks with another fit')

    def test_priority_keeps_manual_work_first_and_oldest_automatic_exploration(self):
        manual = {'id': 'm', 'automatic': False, 'created_at': 5}
        oldest = {'id': 'o', 'automatic': True, 'created_at': 1}
        signal = {'id': 's', 'automatic': True, 'created_at': 3,
                  'priority': {'covariance_alert': True, 'review_score': 2.}}
        clear = {'id': 'c', 'automatic': True, 'created_at': 2, 'priority': {'flux_status': 'clear'}}
        rows = [oldest, clear, signal, manual]
        self.assertEqual([r['id'] for r in sorted(rows, key=inv.admission_key)], ['m', 's', 'c', 'o'])
        self.assertEqual([r['id'] for r in sorted(rows, key=lambda r: inv.admission_key(r, True))], ['m', 'o', 'c', 's'])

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
