import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import zipfile

from app.result_storage import compact_results, restore_results, members, ARCHIVE
from app.runner import _native_output, _artifacts, _create_submission_package
from app.storage import cleanup_generated, mark_submitted


class ResultStorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve() / '00000000-0000-0000-0000-000000000001'
        self.originals = {
            'output/AAVSO_Files/AAVSO_target.txt': b'#OBSCODE=TEST\n' + b'2459999,1,.01,1\n' * 5000,
            'output/temp/FinalParams_target.json': b'{"scientific":"' + b'measurement ' * 5000 + b'"}',
            'output/temp/FinalLightCurve_target.csv': b'time,flux\n' * 5000,
            'output/FinalLightCurve_target.png': b'original PNG bytes\x00\xff',
            'output/Diagnostics/comp1/FinalParams_comp.json': b'{}',
        }
        for name, data in self.originals.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        for name in ('dataset/raw.fits', 'inits.json', 'submission.zip', 'exotic.log'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'preserved original')

    def test_lossless_compaction_native_reads_and_artifact_metadata(self):
        before = [a.model_dump() for a in _artifacts(self.root)]
        result = compact_results(self.root)
        self.assertLess(result['archive_bytes'], result['original_bytes'])
        self.assertFalse((self.root / 'output').exists())
        with zipfile.ZipFile(self.root / ARCHIVE) as bundle:
            self.assertIsNone(bundle.testzip())
            self.assertEqual({n: bundle.read(n) for n in bundle.namelist()}, self.originals)
        self.assertEqual([a.model_dump() for a in _artifacts(self.root)], before)
        native = _native_output(self.root / 'output', 'FinalParams_*.json', prefer_temp=True)
        self.assertEqual(native.read_bytes(), self.originals['output/temp/FinalParams_target.json'])
        self.assertIsNone(compact_results(self.root))
        self.assertFalse((self.root / 'output').exists(), 'Viewing never extracts originals')
        for name in ('dataset/raw.fits', 'inits.json', 'submission.zip', 'exotic.log'):
            self.assertEqual((self.root / name).read_bytes(), b'preserved original')
        restore_results(self.root)
        self.assertFalse((self.root / ARCHIVE).exists())
        self.assertEqual(native.read_bytes(), self.originals['output/temp/FinalParams_target.json'])
        for name, data in self.originals.items():
            self.assertEqual((self.root / name).read_bytes(), data)

    def test_failed_archive_verification_keeps_every_original(self):
        with patch('zipfile.ZipFile.read', return_value=b'corrupt archive bytes'):
            with self.assertRaisesRegex(ValueError, 'verification'):
                compact_results(self.root)
        self.assertFalse((self.root / ARCHIVE).exists())
        for name, data in self.originals.items():
            self.assertEqual((self.root / name).read_bytes(), data)

    def test_oversized_private_artifacts_stay_loose_and_downloadable(self):
        with (self.root / 'output/large.bin').open('wb') as stream:
            stream.truncate(256 * 1024 ** 2 + 1)
        self.assertIsNone(compact_results(self.root))
        self.assertFalse((self.root / ARCHIVE).exists())
        self.assertTrue((self.root / 'output/large.bin').is_file())

    def test_interrupted_loose_copy_removal_is_readable_and_recoverable(self):
        original = Path.unlink
        count = 0
        def interrupted(path, *args, **kwargs):
            nonlocal count
            if 'output' in path.parts:
                count += 1
                if count == 2:
                    raise OSError('interrupted cleanup')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'unlink', interrupted):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                compact_results(self.root)
        with zipfile.ZipFile(self.root / ARCHIVE) as bundle:
            self.assertEqual({n: bundle.read(n) for n in bundle.namelist()}, self.originals)
        restore_results(self.root)
        for name, data in self.originals.items():
            self.assertEqual((self.root / name).read_bytes(), data)

    def test_symlinks_and_modified_loose_results_are_never_removed(self):
        link = self.root / 'output/linked.txt'
        link.symlink_to(self.root / 'inits.json')
        with self.assertRaises(ValueError):
            compact_results(self.root)
        self.assertTrue(link.is_symlink())
        link.unlink()
        compact_results(self.root)
        path = self.root / next(iter(self.originals))
        path.parent.mkdir(parents=True)
        path.write_bytes(b'changed results')
        with self.assertRaisesRegex(ValueError, 'differ'):
            restore_results(self.root)
        self.assertEqual(path.read_bytes(), b'changed results')
        self.assertTrue((self.root / ARCHIVE).exists())

    def test_unsafe_archive_members_are_rejected_before_extraction(self):
        for name in ('../outside.txt', 'output/../outside.txt', 'output\\outside.txt', '/output/private.txt'):
            with self.subTest(name=name):
                with zipfile.ZipFile(self.root / ARCHIVE, 'w') as bundle:
                    bundle.writestr(name, b'bad')
                with self.assertRaises(ValueError):
                    restore_results(self.root)
                self.assertTrue((self.root / ARCHIVE).exists())

    def test_automatic_compaction_requires_completed_state_and_confirmed_receipt(self):
        for state in ('succeeded', 'failed', 'running'):
            result = cleanup_generated(self.root.parent, {self.root.name: state})
            self.assertEqual(result['result_jobs_compacted'], 0)
        mark_submitted(self.root, 'https://apps.aavso.org/exosite/g/123/')
        result = cleanup_generated(self.root.parent, {self.root.name: 'running'})
        self.assertEqual(result['result_jobs_compacted'], 0)
        result = cleanup_generated(self.root.parent, {self.root.name: 'succeeded'})
        self.assertEqual(result['result_jobs_compacted'], 1)
        self.assertGreater(result['result_bytes_saved'], 0)
        restore_results(self.root)
        result = cleanup_generated(self.root.parent, {self.root.name: 'succeeded'})
        self.assertEqual(result['result_jobs_compacted'], 0, 'Materialized submission files remain available for an hour')

    def test_package_download_materializes_and_preserves_its_original_inputs(self):
        compact_results(self.root)
        _create_submission_package(self.root / 'output')
        with zipfile.ZipFile(self.root / 'submission.zip') as bundle:
            self.assertEqual(bundle.read('AAVSO_target.txt'), self.originals['output/AAVSO_Files/AAVSO_target.txt'])
            self.assertEqual(bundle.read('FinalLightCurve_target.png'), self.originals['output/FinalLightCurve_target.png'])
        self.assertFalse((self.root / ARCHIVE).exists())


if __name__ == '__main__':
    unittest.main()
