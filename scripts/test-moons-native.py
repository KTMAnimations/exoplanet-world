"""Real native children + HTTP coordinator: interruption, ranges and receipts."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from threading import Event
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services'), str(ROOT / 'services/worker')]
from local_runner.cloud import CloudConnection, CloudError
from local_runner.moons import MoonsPool, Task, MIB, GIB
from app.moons.store import Store


def until(test, timeout=100):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = test()
        if result:
            return result
        time.sleep(.1)
    raise AssertionError('Timed out waiting for native Moons: ' + str(test))


class FixtureCloud(CloudConnection):
    def __init__(self, root, server, peer=None):
        super().__init__(root, server, 0)
        self.peer = peer or str(uuid4())
        self.connection = {'id': self.peer, 'token': 'moons-local-test', 'user': {'id': 'native-test'}}
        self.lose_receipt = False
        self.interrupt_transfer = False
        self.resumes = 0
        self.replayed = 0
        self.downloads = []
        self.archive_waits = 0

    def translate(self, path):
        return '/moons/contribute/' + self.peer + path.removeprefix('/api/local/moons')

    def request(self, method, path, **options):
        result = super().request(method, self.translate(path), **options)
        if path.endswith('/results'):
            self.replayed += bool(result.get('duplicate'))
            if self.lose_receipt:
                self.lose_receipt = False
                raise CloudError('Simulated lost acceptance response')
        return result

    @contextmanager
    def stream(self, path, **options):
        if self.archive_waits < 2:
            self.archive_waits += 1
            self.assert_async = options.get('params',{}).get('prepare')=='async'
            yield httpx.Response(202,json={'state':'preparing'},headers={'Retry-After':'2'})
            return
        with super().stream(self.translate(path), **options) as response:
            range_header = (options.get('headers') or {}).get('Range', '')
            self.resumes += bool(range_header and range_header != 'bytes=0-0')
            if not range_header:
                self.downloads.append(path.rsplit('/', 1)[-1])
            if self.interrupt_transfer and not range_header:
                self.interrupt_transfer = False
                class InterruptedResponse:
                    headers, status_code = response.headers, response.status_code
                    def iter_bytes(self, _size):
                        yield next(response.iter_bytes(1024))
                        raise CloudError('Simulated dropped input connection')
                yield InterruptedResponse()
            else:
                yield response


class Resources(unittest.TestCase):
    def test_progress_distinguishes_new_evaluations_from_repeated_reads(self):
        with tempfile.TemporaryDirectory(prefix='moons-progress-') as directory, \
             patch('local_runner.moons.time.time', return_value=100) as clock:
            task=Task(SimpleNamespace(scratch=Path(directory)), {'id':'a'*64})
            clock.return_value=101
            task.update_progress('Fitting planet orbit', evaluations=32)
            self.assertEqual(task.updated_at,101000)
            clock.return_value=121
            task.update_progress('Fitting planet orbit', evaluations=32)
            self.assertEqual(task.updated_at,101000)
            task.update_progress('Fitting planet orbit', evaluations=64)
            self.assertEqual(task.updated_at,121000)
            self.assertIsNone(task.progress)
            task.update_progress('Testing exomoon orbits',25,{'completed':2048,'total':8192,'unit':'configurations'})
            self.assertIsNone(task.evaluations)
            self.assertEqual(task.count['completed'],2048)
            self.assertEqual(task.started_at,100000)

    def test_auto_pool_shares_memory_and_accounts_for_unallocated_inputs(self):
        with tempfile.TemporaryDirectory(prefix='moons-resources-') as directory, \
                patch('local_runner.moons.resources.cpu_count', return_value=12), \
                patch('local_runner.moons.resources.memory', return_value=(64*GIB, 48*GIB)):
            pool = MoonsPool(SimpleNamespace(), directory)
            self.assertTrue(pool.automatic)
            self.assertFalse(pool.enabled, 'automatic resources must never start contribution')
            self.assertEqual(pool.workers, 8)
            self.assertGreater(pool.max_memory, 32*GIB, 'avoid the old fixed pool ceiling')
            self.assertEqual(pool.memory_per_worker, pool.max_memory, 'large tasks may borrow the shared pool')
            free = 48*GIB - pool.headroom
            self.assertEqual(pool.task_memory_budget(48*GIB), free)
            task = SimpleNamespace(done=Event(), process=None, assignment={'memory_bytes': 4*GIB})
            pool.tasks['downloading'] = task
            self.assertEqual(pool.task_memory_budget(48*GIB), free - 4*GIB, 'reserve arrays before the child starts')
            task.process = SimpleNamespace(pid=123, poll=lambda: None)
            with patch('local_runner.moons.resources.process_rss_bytes', return_value=GIB):
                self.assertEqual(pool.task_memory_budget(47*GIB), free - 4*GIB, 'RSS is already absent from available RAM')
                self.assertEqual(pool.task_memory_budget(GIB), 0, 'stop admission under memory pressure')
            task.done.set()
            self.assertEqual(pool.task_memory_budget(48*GIB), free)
            pool.configure(enabled=False, automatic=False)
            self.assertFalse(pool.automatic)
            self.assertLessEqual(pool.memory_per_worker * pool.workers, pool.max_memory)
            pool.configure(enabled=False, automatic=True)
            restored = MoonsPool(SimpleNamespace(), directory)
            self.assertTrue(restored.automatic)
            self.assertEqual(restored.workers, 8)
            with self.assertRaises(ValueError):
                restored.configure(enabled=False, automatic='yes')


class Native(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='moons-native-')
        cls.root = Path(cls.temporary.name)
        cls.backend = cls.root / 'moons-backend'
        with socket.socket() as available:
            available.bind(('127.0.0.1', 0)); port = available.getsockname()[1]
        cls.url = f'http://127.0.0.1:{port}'
        cls.log = (cls.root / 'server.log').open('w')
        cls.server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'moons-api:app', '--app-dir',
            str(ROOT / 'scripts/fixtures'), '--host', '127.0.0.1', '--port', str(port)], cwd=ROOT,
            env={**os.environ, 'MOONS_TEST_ROOT': str(cls.backend), 'MOONS_TEST_BUDGET': '8192',
                 'MOONS_TEST_DEEP_BUDGET': '16384'}, stdout=cls.log, stderr=cls.log)
        def ready():
            try:
                return httpx.get(cls.url + '/__test/state', timeout=1).status_code == 200
            except httpx.HTTPError:
                return False
        until(ready, 30)
        cls.store = Store(cls.backend)

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate(); cls.server.wait(timeout=10)
        cls.log.close(); cls.temporary.cleanup()

    def test_real_children_resume_stream_checkpoint_and_idempotent_receipt(self):
        local = self.root / 'computer-a'
        cloud = FixtureCloud(local / 'private', self.url)
        cloud.interrupt_transfer = cloud.lose_receipt = True
        reservation = []
        with patch('local_runner.moons.resources.cpu_count', return_value=3):
            pool = MoonsPool(cloud, local, reserve=reservation.append)
            pool.configure(enabled=True)
        self.assertTrue(pool.automatic)
        self.assertEqual(pool.workers, 2)
        self.assertTrue(pool.start())
        pools = [pool]
        try:
            until(lambda: self.store.peer_summary(cloud.peer)['submitted'] >= 4, 100)
            self.assertGreaterEqual(cloud.resumes, 1)
            self.assertEqual(cloud.archive_waits,2)
            self.assertTrue(cloud.assert_async)
            self.assertEqual(cloud.replayed, 1)
            self.assertEqual(len(cloud.downloads), len(set(cloud.downloads)))
            def checkpoint():
                with self.store.connection() as db:
                    row = db.execute("SELECT c.task,c.payload FROM checkpoints c JOIN tasks t ON t.id=c.task JOIN leases l ON l.task=c.task WHERE t.stage='joint' AND l.peer=?", (cloud.peer,)).fetchone()
                return dict(row) if row else None
            saved = until(checkpoint)
            task_id = saved['task']
            pool.configure(enabled=False)
            until(lambda: not pool.tasks, 30)
            self.assertEqual(self.store.assignments(cloud.peer, pool.instance), [])
            until(lambda: reservation[-1] == 0, 10)
            pool.stop()
            self.assertFalse(pool.thread.is_alive())
            self.assertIsNone(self.store.result(task_id))
            with self.store.connection() as db:
                prior = json.loads(db.execute('SELECT payload FROM checkpoints WHERE task=?', (task_id,)).fetchone()[0])
            self.assertGreater(prior['science']['search']['evaluations'], 0)

            # Restart the helper with the same connected computer identity.
            restored = MoonsPool(cloud, local, reserve=reservation.append)
            pools.append(restored)
            restored.configure(enabled=True, workers=2, memory_mib=1024)
            restored.start()
            until(lambda: self.store.result(task_id), 100)
            self.assertGreaterEqual(self.store.task(task_id)['attempts'], 2)
            result = self.store.result(task_id)
            self.assertEqual(result['fit']['evaluations'], 8192)
            restored.configure(enabled=False)
            until(lambda: not restored.tasks, 30)
            with self.store.connection() as db:
                count = db.execute('SELECT COUNT(*) FROM results WHERE peer=?', (cloud.peer,)).fetchone()[0]
                pins = db.execute('SELECT COUNT(*) FROM cache_pins').fetchone()[0]
            self.assertEqual(self.store.peer_summary(cloud.peer)['submitted'], count)
            self.assertEqual(pins, 0)
            self.assertLessEqual(restored.cache.summary()['stored_bytes'], 1024*MIB)
            self.assertTrue(all(not task.process or task.process.poll() is not None for task in restored.tasks.values()))
            print(json.dumps({'native_results': count, 'resumed_evaluations': prior['science']['search']['evaluations'],
                'range_resumes': cloud.resumes, 'idempotent_receipts': cloud.replayed,
                'local_cache': restored.cache.summary()}), flush=True)
        finally:
            for item in pools:
                item.configure(enabled=False); item.stop()
            cloud.close()

    def test_exclusive_helper_lock_and_configuration(self):
        root = self.root / 'computer-b'
        cloud = FixtureCloud(root / 'private', self.url)
        first = MoonsPool(cloud, root)
        second = MoonsPool(cloud, root)
        try:
            self.assertTrue(first.start())
            self.assertFalse(second.start())
            self.assertIn('Another helper', second.error)
            with self.assertRaises(ValueError):
                first.configure(enabled=True, workers=9)
            self.assertEqual(self.store.peer_summary(cloud.peer)['submitted'], 0)
            orphan = first.scratch / ('a'*64); orphan.mkdir()
            (orphan/'checkpoint.json').write_text('{}')
            (orphan/'user-note.txt').write_text('keep this unknown file')
            first.trim()
            self.assertFalse((orphan/'checkpoint.json').exists())
            self.assertEqual((orphan/'user-note.txt').read_text(), 'keep this unknown file')
        finally:
            first.stop(); second.stop(); cloud.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
