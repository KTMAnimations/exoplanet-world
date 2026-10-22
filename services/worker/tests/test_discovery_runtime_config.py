import io
import json
import os
from pathlib import Path
from queue import Queue
import tempfile
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from app.discovery import archive, execution, ledger, network, runtime, search_cache


class DiscoveryRuntimeConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        settings = {key: value for key, value in os.environ.items()
                    if not key.startswith(('EXOPLANET_WORLD_', 'EXORELAY_'))}
        settings['EXOPLANET_WORLD_WORK_ROOT'] = str(Path(self.tmp.name) / 'current')
        settings['EXORELAY_WORK_ROOT'] = str(Path(self.tmp.name) / 'legacy')
        env = patch.dict(os.environ, settings, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def job(self, operation='search'):
        owner, job_id = str(uuid4()), str(uuid4())
        job = {'id': job_id, 'owner': owner, 'operation': operation, 'state': 'queued',
               'created_at': time.time(), 'targets': ['123'], 'sectors': [1], 'shared': False}
        path = archive.root() / 'jobs' / owner / job_id / 'job.json'
        archive.atomic_json(path, job)
        return path, job

    def test_current_runtime_root_indexes_new_writes_without_restart(self):
        self.assertEqual(ledger.jobs(), [])  # Initialize before the authoritative write.
        with ledger.connection() as db:
            self.assertIn('jobs_investigation_scan', {row['name'] for row in db.execute('PRAGMA index_list(jobs)')})
        path, job = self.job()
        self.assertEqual(ledger.jobs()[0]['id'], job['id'])
        self.assertTrue(path.is_relative_to(Path(os.environ['EXOPLANET_WORLD_WORK_ROOT'])))
        self.assertFalse(Path(os.environ['EXORELAY_WORK_ROOT']).exists())

    def test_worker_launch_sets_matching_roots_and_parent_identity(self):
        with patch.object(execution.subprocess, 'Popen') as launch, patch.object(execution, 'Thread'):
            execution.Worker().launch()
        env = launch.call_args.kwargs['env']
        expected = str(Path(os.environ['EXOPLANET_WORLD_WORK_ROOT']).resolve())
        self.assertEqual(env['EXOPLANET_WORLD_WORK_ROOT'], expected)
        self.assertEqual(env['EXORELAY_WORK_ROOT'], expected)
        self.assertEqual(env['EXOPLANET_WORLD_DISCOVERY_PARENT_PID'], str(os.getpid()))
        self.assertEqual(env['EXORELAY_DISCOVERY_PARENT_PID'], str(os.getpid()))

    def test_worker_budget_current_names_win_and_legacy_names_still_work(self):
        manager = SimpleNamespace(worker_count=1)
        legacy = {'EXORELAY_DISCOVERY_RECYCLE_JOBS': '3', 'EXORELAY_DISCOVERY_TIMEOUT_SECONDS': '11',
                  'EXORELAY_DISCOVERY_RECYCLE_RSS_BYTES': str(200 * 1024**2)}
        with patch.dict(os.environ, legacy):
            pool = execution.WorkerPool(manager)
            self.assertEqual((pool.max_jobs, pool.timeout, pool.max_rss), (3, 11., 200 * 1024**2))
            with patch.dict(os.environ, {'EXOPLANET_WORLD_DISCOVERY_RECYCLE_JOBS': '5',
                                        'EXOPLANET_WORLD_DISCOVERY_TIMEOUT_SECONDS': '17',
                                        'EXOPLANET_WORLD_DISCOVERY_RECYCLE_RSS_BYTES': str(300 * 1024**2)}):
                pool = execution.WorkerPool(manager)
                self.assertEqual((pool.max_jobs, pool.timeout, pool.max_rss), (5, 17., 300 * 1024**2))

    def test_network_and_cache_budgets_honor_current_names(self):
        import fcntl
        attempts = []
        def flock(stream, flags):
            if flags & fcntl.LOCK_NB:
                attempts.append(stream)
                if len(attempts) == 1:
                    raise BlockingIOError()
        with patch.dict(os.environ, {'EXOPLANET_WORLD_DISCOVERY_NETWORK_SLOTS': '2',
                                    'EXORELAY_DISCOVERY_NETWORK_SLOTS': '1'}), patch.object(fcntl, 'flock', side_effect=flock):
            with network.global_slot():
                self.assertTrue((archive.root() / 'locks' / 'network-1.lock').exists())
        store = archive.root() / 'artifacts' / 'search-cache'
        store.mkdir(parents=True)
        with patch.dict(os.environ, {'EXOPLANET_WORLD_DISCOVERY_SEARCH_CACHE_BYTES': '0',
                                    'EXORELAY_DISCOVERY_SEARCH_CACHE_BYTES': '1000'}):
            self.assertFalse(search_cache._trim(store, 1, store / 'new'))

    def test_persistent_runtime_uses_current_resource_limits_and_job_identity(self):
        import resource
        directory = Path(self.tmp.name) / 'job'
        directory.mkdir()
        command = {'job': 'current-job', 'directory': str(directory)}
        settings = {'EXOPLANET_WORLD_DISCOVERY_PARENT_PID': '123', 'EXORELAY_DISCOVERY_PARENT_PID': '456',
                    'EXOPLANET_WORLD_DISCOVERY_WORKER_MEMORY_BYTES': str(512 * 1024**2),
                    'EXORELAY_DISCOVERY_WORKER_MEMORY_BYTES': str(1024 * 1024**2),
                    'EXOPLANET_WORLD_DISCOVERY_CPU_SECONDS': '7', 'EXORELAY_DISCOVERY_CPU_SECONDS': '13'}
        seen = {}
        def main(folder):
            seen.update(current=os.environ['EXOPLANET_WORLD_DISCOVERY_CURRENT_JOB'],
                        legacy=os.environ['EXORELAY_DISCOVERY_CURRENT_JOB'])
        with patch.dict(os.environ, settings), patch.object(runtime.sys, 'platform', 'linux'), \
                patch.object(runtime.os, 'getppid', return_value=123), patch.object(runtime.os, 'nice'), \
                patch('ctypes.CDLL'), patch.object(resource, 'setrlimit') as limit, \
                patch.object(resource, 'getrlimit', return_value=(-1, -1)), \
                patch.object(resource, 'getrusage', return_value=SimpleNamespace(ru_utime=2., ru_stime=1., ru_maxrss=1)), \
                patch('app.discovery.limits.FILE_BYTES', 64 * 1024**2), \
                patch('app.discovery.process.main', side_effect=main), \
                patch.object(runtime.sys, 'stdin', io.StringIO(json.dumps(command) + '\n')), \
                patch.object(runtime.sys, 'stdout', io.StringIO()):
            runtime.serve()
        limit.assert_any_call(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
        limit.assert_any_call(resource.RLIMIT_FSIZE, (64 * 1024**2, 64 * 1024**2))
        limit.assert_any_call(resource.RLIMIT_CPU, (10, -1))
        self.assertEqual(seen, {'current': 'current-job', 'legacy': 'current-job'})

    def test_private_investigations_wait_for_global_resume_and_are_dispatchable(self):
        _, investigation = self.job('investigate')
        _, manual = self.job()
        self.assertEqual(ledger.claim('manual', shared_enabled=False)['id'], manual['id'])
        self.assertIsNone(ledger.claim('paused', shared_enabled=False))
        self.assertEqual(ledger.claim('resumed', shared_enabled=True)['id'], investigation['id'])

    def test_running_private_investigation_pauses_and_resumes_with_survey(self):
        path, job = self.job('investigate')
        job['state'] = 'running'
        archive.atomic_json(path, job)
        manager = SimpleNamespace(worker_count=1, stopping=Event(), current=None)
        pool = execution.WorkerPool(manager)
        worker = pool.workers[0]
        worker.job, worker.path = job, path
        worker.process = Mock(pid=12345)
        worker.process.poll.return_value = None
        worker.responses = Queue()
        worker.next_storage = time.monotonic() + 60
        with patch.object(execution.os, 'killpg'):
            pool.tick(False, False)
            self.assertEqual(json.loads(path.read_text())['pause_reason'], 'inactive')
            pool.tick(True, False)
            self.assertEqual(json.loads(path.read_text())['state'], 'running')


if __name__ == '__main__':
    unittest.main()
