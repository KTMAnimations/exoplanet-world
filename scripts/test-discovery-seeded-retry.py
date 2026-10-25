#!/usr/bin/env python3
import fcntl
from concurrent.futures import ThreadPoolExecutor
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


fixture = module('runner_fixture', 'test-discovery-seeded-runner.py')
retry = module('retry', 'retry-discovery-seeded-coverage.py')
runner = fixture.runner


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        fixture.SeededRunnerTests.setUp(self)
        runner.freeze(self.manifest, self.output, 4, 2, 60)
        self.protocol = runner.read(self.output / 'protocol.json')
        self.case = self.protocol['cases'][0]
        self.folder = self.output / 'cases' / self.case['key']
        self.attempt = self.root / 'recovery'
        for n, state in enumerate(('complete', 'running')):
            payload = {'seed': self.case['seeds'][n], 'input_sha256': self.case['input_sha256'],
                       'state': state, 'candidates': [{'rank': 1}]}
            runner.save(self.folder / f'seed-{n:03}.json', {'payload': payload, 'sha256': runner.seed_digest(payload)})
        runner.save(self.output / 'status.json', {'state': 'terminal'})
        runner.save(self.output / 'complete.json', {'state': 'terminal',
                    'protocol_sha256': runner.digest(self.output / 'protocol.json'),
                    'results': [{**self.protocol['tasks'][0], 'task': 0, 'state': 'timeout_unresolved'}]})

    def test_recovery_uses_original_worker_and_preserves_completed_evidence(self):
        from app.discovery import seeded_coverage
        before = {name: (self.output / name).read_bytes() for name in ('protocol.json', 'complete.json', 'status.json')}
        complete = (self.folder / 'seed-000.json').read_bytes()
        partial = (self.folder / 'seed-001.json').read_bytes()
        def execute(original, root, attempt, task, seconds, lock_fd):
            self.assertEqual(seconds, 120)
            original.worker(root, task)
            return {'task': task, 'state': 'terminal', 'exit_code': 0, 'seconds': 0.01}
        with patch.object(retry, 'launch', side_effect=execute) as launch, patch.object(
                seeded_coverage, 'follow_seed', return_value={'candidates': [{'rank': 1}, {'rank': 2}]}) as follow:
            result = retry.run(self.output, self.attempt, 120, 1)
        follow.assert_called_once()
        launch.assert_called_once()
        self.assertEqual((self.folder / 'seed-000.json').read_bytes(), complete)
        self.assertEqual((self.attempt / 'prior/cases' / self.case['key'] / 'seed-001.json').read_bytes(), partial)
        self.assertEqual(result['after_counts'], {'complete': 2})
        self.assertTrue(result['all_declared_seeds_complete'])
        self.assertEqual({name: (self.output / name).read_bytes() for name in before}, before)
        with patch.object(retry, 'launch', side_effect=AssertionError('completed work must be reused')):
            second = retry.run(self.output, self.root / 'second', 120, 1)
        self.assertEqual(second['results'], [])

    def test_live_lock_and_nonterminal_first_pass_are_rejected_without_writes(self):
        with (self.output / '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, 'still active'):
                retry.run(self.output, self.attempt, 120, 1)
        self.assertFalse(self.attempt.exists())
        runner.save(self.output / 'status.json', {'state': 'running'})
        with self.assertRaisesRegex(ValueError, 'not terminal'):
            retry.run(self.output, self.attempt, 120, 1)
        self.assertFalse(self.attempt.exists())

    def test_tampered_seeds_and_first_pass_coverage_are_rejected(self):
        path = self.folder / 'seed-001.json'
        original = path.read_bytes()
        value = runner.read(path); value['payload']['candidates'] = []
        runner.save(path, value)
        with self.assertRaisesRegex(ValueError, 'Changed published seed'):
            retry.run(self.output, self.attempt, 120, 1)
        self.assertFalse(self.attempt.exists())
        path.write_bytes(original)
        complete = runner.read(self.output / 'complete.json'); complete['results'] = []
        runner.save(self.output / 'complete.json', complete)
        with self.assertRaisesRegex(ValueError, 'coverage is incomplete'):
            retry.run(self.output, self.attempt, 120, 1)

    def test_timeout_remains_unresolved_and_cannot_increase_concurrency(self):
        with self.assertRaisesRegex(ValueError, 'concurrency'):
            retry.run(self.output, self.attempt, 120, 5)
        self.assertFalse(self.attempt.exists())
        with patch.object(retry, 'launch', return_value={'task': 0, 'state': 'timeout_unresolved', 'exit_code': -15}):
            result = retry.run(self.output, self.attempt, 120, 1)
        self.assertFalse(result['all_declared_seeds_complete'])
        self.assertEqual(result['remaining_tasks'], [0])
        self.assertEqual(result['after_counts'], {'complete': 1, 'running': 1})

    def test_completed_seed_changes_do_not_receive_success_receipt(self):
        def corrupt(original, *args):
            path = self.folder / 'seed-000.json'; saved = original.read(path)
            saved['payload']['candidates'] = []
            saved['sha256'] = original.seed_digest(saved['payload'])
            original.save(path, saved)
            return {'task': 0, 'state': 'terminal', 'exit_code': 0}
        with patch.object(retry, 'launch', side_effect=corrupt):
            with self.assertRaisesRegex(ValueError, 'completed first-pass seed was changed'):
                retry.run(self.output, self.attempt, 120, 1)
        self.assertFalse((self.attempt / 'complete.json').exists())

    def test_recorded_scientific_failure_is_not_repeated_with_more_wall_time(self):
        path = self.folder / 'seed-001.json'
        saved = runner.read(path)
        saved['payload'].update(state='failed', error='ValueError: Period search exceeds this follow-up budget')
        saved['sha256'] = runner.seed_digest(saved['payload'])
        runner.save(path, saved)
        original = path.read_bytes()
        with patch.object(retry, 'launch', side_effect=AssertionError('unchanged scientific limit')):
            result = retry.run(self.output, self.attempt, 120, 1)
        self.assertEqual(result['results'], [])
        self.assertEqual(result['remaining_tasks'], [0])
        self.assertFalse(result['all_declared_seeds_complete'])
        self.assertEqual(path.read_bytes(), original)

    def test_child_keeps_exclusion_lock_and_timeout_releases_it(self):
        marker = self.root / 'child-started'
        script = self.root / 'sleeping-worker.py'
        script.write_text('from pathlib import Path\nimport time\n'
                          f'Path({str(marker)!r}).write_text("started")\ntime.sleep(30)\n')
        original = SimpleNamespace(__file__=str(script), save=runner.save)
        lock_path = self.output / '.lock'
        lock = lock_path.open('a'); self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(retry.launch, original, self.output, self.attempt, 0, 2, lock.fileno())
            deadline = time.monotonic() + 1.5
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(marker.exists())
            lock.close()  # Simulate the coordinator losing its descriptor.
            with lock_path.open('a') as competitor:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(competitor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = job.result(timeout=5)
        self.assertEqual(result['state'], 'timeout_unresolved')
        with lock_path.open('a') as competitor:
            fcntl.flock(competitor, fcntl.LOCK_EX | fcntl.LOCK_NB)


if __name__ == '__main__':
    unittest.main()
