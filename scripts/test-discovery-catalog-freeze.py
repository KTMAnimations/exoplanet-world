"""Offline checks for reproducible catalogue preparation and rejected resumes."""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('catalog', Path(__file__).with_name('benchmark-discovery-catalog.py'))
catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catalog)


class FrozenManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.truth = {'tid': 123, 'toi': '1.01', 'tfopwg_disp': 'CP'}
        self.hosts = [{'tic': '123', 'partition': 'development',
                       'references': [self.truth], 'selected_sectors': [1],
                       'products': [], 'star': {}}]
        catalog.write(self.root / 'toi-roster.json', [self.truth])
        self.manifest = self.root / 'frozen.json'
        catalog.write(self.manifest, self.hosts)

    def prepare(self):
        argv = ['benchmark', '--root', str(self.root), '--hosts-manifest', str(self.manifest),
                '--prepare-only', '--name', 'frozen', '--review-policy', 'current-survey']
        with patch('sys.argv', argv), patch.object(catalog, 'initialize'), \
             patch.object(catalog, 'roster', side_effect=AssertionError('Roster refreshed')), \
             patch.object(catalog, 'prepare', side_effect=AssertionError('Archive refreshed')):
            catalog.main()

    def test_frozen_inputs_are_reused_without_archive_queries(self):
        self.prepare()
        self.assertEqual(json.loads((self.root / 'frozen-hosts.json').read_text()), self.hosts)
        self.prepare()  # An identical resume is allowed.

    def test_rejected_resume_preserves_existing_evidence(self):
        self.prepare()
        paths = [self.root / ('frozen-' + name + '.json') for name in ('hosts', 'settings')]
        original = [p.read_bytes() for p in paths]
        self.hosts[0]['star'] = {'radius': 2}
        catalog.write(self.manifest, self.hosts)
        with self.assertRaisesRegex(ValueError, 'different inputs'):
            self.prepare()
        self.assertEqual([p.read_bytes() for p in paths], original)

    def test_missing_second_signal_is_not_silently_accepted(self):
        catalog.write(self.root / 'toi-roster.json', [self.truth, {**self.truth, 'toi': '1.02'}])
        with self.assertRaisesRegex(ValueError, 'references differ'):
            self.prepare()

    def test_duplicate_hosts_are_rejected(self):
        catalog.write(self.manifest, self.hosts * 2)
        with self.assertRaisesRegex(ValueError, 'duplicate TICs'):
            self.prepare()


if __name__ == '__main__':
    unittest.main()
