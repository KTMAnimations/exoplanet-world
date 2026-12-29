import os
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from collections import namedtuple

from app.storage import cleanup_generated, require_space, StorageFullError


class StorageTests(unittest.TestCase):
    def test_only_derived_files_are_removed_and_missing_originals_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            states = {}
            jobs = []
            for index, state in enumerate(['succeeded', 'running', 'queued', 'ready', None, 'succeeded']):
                job = root / f'00000000-0000-0000-0000-{index:012d}'
                jobs.append(job)
                for name in ['dataset', 'output', 'science-input', 'preview-calibration']:
                    (job / name).mkdir(parents=True)
                    (job / name / 'preserve.fits').write_bytes(b'data')
                for name in ['input.zip', 'reduction-selection.json', 'frame-exclusions.json', 'reference-wcs.fits']:
                    (job / name).write_bytes(b'original')
                (job / 'observation-review.json').write_text(json.dumps({'frames':[{'path':'preserve.fits'}]}))
                if state:
                    states[job.name] = state
                os.utime(job / 'preview-calibration', (1, 1))
            (jobs[-1] / 'dataset' / 'preserve.fits').unlink()
            report = cleanup_generated(root, states, budget=0, now=time.time())
            self.assertGreater(report['science_input_bytes'], 0)
            self.assertFalse((jobs[0] / 'science-input').exists())
            self.assertFalse((jobs[0] / 'preview-calibration').exists())
            self.assertFalse((jobs[3] / 'preview-calibration').exists())
            self.assertTrue((jobs[3] / 'science-input').exists())
            for job in [jobs[1], jobs[2], jobs[4], jobs[5]]:
                self.assertTrue((job / 'preview-calibration' / 'preserve.fits').exists())
                self.assertTrue((job / 'science-input' / 'preserve.fits').exists())
            for job in jobs:
                self.assertEqual((job / 'input.zip').read_bytes(), b'original')
                self.assertEqual((job / 'output' / 'preserve.fits').read_bytes(), b'data')
                self.assertEqual((job / 'frame-exclusions.json').read_bytes(), b'original')

    def test_recently_viewed_caches_and_symlink_targets_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job = root / '00000000-0000-0000-0000-000000000001'
            (job / 'dataset').mkdir(parents=True)
            (job / 'dataset' / 'raw.fits').write_bytes(b'raw')
            (job / 'observation-review.json').write_text(json.dumps({'frames':[{'path':'raw.fits'}]}))
            cache = job / 'preview-calibration'
            cache.mkdir()
            (cache / 'pixels').write_bytes(b'pixels')
            os.utime(cache, (1, 1))
            (job / '.cache-access').touch()
            cleanup_generated(root, {job.name:'ready'}, budget=0)
            self.assertTrue((cache / 'pixels').exists())
            (job / 'science-input').symlink_to(job / 'dataset', target_is_directory=True)
            cleanup_generated(root, {job.name:'succeeded'}, budget=0)
            self.assertEqual((job / 'dataset' / 'raw.fits').read_bytes(), b'raw')

    def test_cache_budget_evicts_oldest_and_expiry_operates_under_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            states = {}
            for index, age in enumerate([100, 200, 8 * 86400]):
                job = root / f'00000000-0000-0000-0000-{index:012d}'
                (job / 'dataset').mkdir(parents=True)
                (job / 'dataset' / 'raw.fits').write_bytes(b'raw')
                (job / 'observation-review.json').write_text(json.dumps({'frames':[{'path':'raw.fits'}]}))
                cache = job / 'preview-calibration'
                cache.mkdir()
                (cache / 'pixels').write_bytes(b'1234567890')
                os.utime(cache, (1000000-age, 1000000-age))
                states[job.name] = 'ready'
            report = cleanup_generated(root, states, budget=10, idle_age=0, now=1000000)
            self.assertEqual(report['preview_jobs'], 2)
            self.assertTrue((root / '00000000-0000-0000-0000-000000000000' / 'preview-calibration').exists())

    def test_reserve_includes_next_allocation(self):
        disk = namedtuple('Disk', 'total used free')(10000, 8000, 2000)
        with patch.dict(os.environ, {'EXOPLANET_WORLD_MIN_FREE_BYTES':'1000'}), patch('app.storage.shutil.disk_usage', return_value=disk):
            require_space(Path('/'), 1000)
            with self.assertRaises(StorageFullError):
                require_space(Path('/'), 1001)

    def test_running_exotic_is_stopped_before_using_the_disk_reserve(self):
        from app.runner import wait_for_process
        from unittest.mock import MagicMock
        process = MagicMock()
        with patch('app.runner.require_space', side_effect=StorageFullError('Storage is low')), patch('app.runner.stop_process') as stop:
            with self.assertRaises(StorageFullError):
                wait_for_process(process, 20, storage_path=Path('/work'))
        stop.assert_called_once_with(process)
        process.wait.assert_not_called()

    def test_generated_cleanup_takes_one_turn_per_observation_and_stops_when_busy(self):
        from contextlib import contextmanager
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            names = [f'0000000{i}-0000-0000-0000-000000000000' for i in range(3)]
            for name in names:
                (root / name / 'preview-calibration').mkdir(parents=True)
                (root / name / 'preview-calibration' / 'frame.npy').write_bytes(b'x' * 10)
            turns = []

            @contextmanager
            def turn():
                turns.append(1)
                yield len(turns) != 2

            result = cleanup_generated(root, {name: 'ready' for name in names}, turn=turn)
            self.assertEqual(result.get('skipped'), 'busy')
            self.assertEqual(len(turns), 2, 'the pass stops at the first busy turn')

            turns.clear()

            @contextmanager
            def free():
                turns.append(1)
                yield True

            cleanup_generated(root, {name: 'ready' for name in names}, turn=free)
            self.assertEqual(len(turns), 3)

    def test_a_cache_reopened_during_the_pass_is_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job = root / '00000000-0000-0000-0000-000000000000'
            cache = job / 'preview-calibration'; cache.mkdir(parents=True)
            (cache / 'frame.npy').write_bytes(b'x' * 100)
            (job / 'dataset').mkdir(); (job / 'dataset' / 'frame.fits').write_bytes(b'original')
            old = time.time() - 10 * 86400
            os.utime(cache, (old, old))

            class Reopened:
                calls = 0
                def get(self, name, default=None):
                    self.calls += 1
                    return 'ready' if self.calls == 1 else 'running'

            with patch('app.storage.has_originals', return_value=True):
                result = cleanup_generated(root, Reopened(), budget=0)
            self.assertTrue(cache.exists())
            self.assertEqual(result['preview_jobs'], 0)

    def test_worker_maintenance_defers_while_a_cache_producer_is_active(self):
        from app import main
        from unittest.mock import MagicMock
        with patch.object(main, 'executions', MagicMock(jobs={'active':object()})), patch('app.main.cleanup_generated') as cleanup:
            self.assertEqual(main.cleanup_storage(), {'skipped':'busy'})
            cleanup.assert_not_called()
