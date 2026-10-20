"""Exercise build cleanup on fixtures only; never touch server paths."""
import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('clean_cache', Path(__file__).with_name('clean-build-cache.py'))
cache = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cache)


class BuildCleanupTests(unittest.TestCase):
    def test_only_idle_target_is_removed_and_default_is_dry_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / 'target'
            target.mkdir()
            (target / 'generated').write_bytes(b'cache')
            installed = root / 'installed-binary'
            installed.write_bytes(b'production')
            for file in [target / 'generated', target]:
                os.utime(file, (1, 1))
            with patch.object(cache, 'TARGET', target), patch.object(cache, 'LOCK', root / 'lock'), patch.object(cache, 'in_use', return_value=False):
                self.assertIn('eligible', cache.clean())
                self.assertTrue(target.exists())
                self.assertIn('removed', cache.clean(True))
                self.assertFalse(target.exists())
                self.assertEqual(installed.read_bytes(), b'production')

    def test_recent_or_in_use_cache_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / 'target'
            target.mkdir()
            with patch.object(cache, 'TARGET', target), patch.object(cache, 'LOCK', root / 'lock'), patch.object(cache, 'in_use', return_value=True):
                self.assertEqual(cache.clean(True)['skipped'], 'build files in use')
            with patch.object(cache, 'TARGET', target), patch.object(cache, 'LOCK', root / 'lock'), patch.object(cache, 'in_use', return_value=False):
                self.assertEqual(cache.clean(True)['skipped'], 'recent build')
                self.assertTrue(target.exists())

    def test_symlink_target_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / 'originals').mkdir()
            (root / 'target').symlink_to(root / 'originals', target_is_directory=True)
            with patch.object(cache, 'TARGET', root / 'target'):
                self.assertRaises(ValueError, cache.clean, True)


if __name__ == '__main__':
    unittest.main()
