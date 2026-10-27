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
spec = importlib.util.spec_from_file_location('pin', Path(__file__).with_name('freeze-discovery-catalog-inputs.py'))
pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin)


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

    def test_missing_hash_prevents_download(self):
        with patch.object(catalog, 'download') as download:
            with self.assertRaisesRegex(ValueError, 'hash unavailable'):
                catalog.download_frozen(self.root, {'dataURL': 'fixture'}, {'input_sha256': {}})
            download.assert_not_called()

    def test_reprocessed_bytes_are_rejected(self):
        item = {'sha256': 'b' * 64}
        with patch.object(catalog, 'download', return_value=item):
            with self.assertRaisesRegex(ValueError, 'bytes changed'):
                catalog.download_frozen(self.root, {'dataURL': 'fixture'}, {'input_sha256': {'fixture': 'a' * 64}})
            self.assertEqual(catalog.download_frozen(self.root, {'dataURL': 'fixture'},
                             {'input_sha256': {'fixture': 'b' * 64}}), item)

    def test_pinning_keeps_missing_hosts_in_denominator(self):
        hosts = [{**self.hosts[0], 'products': [{'dataURL': 'fixture'}]},
                 {**self.hosts[0], 'tic': '456', 'products': [{'dataURL': 'other'}]}]
        outcomes = self.root / 'outcomes.jsonl'
        outcomes.write_text(json.dumps({'tic': '123', 'inputs': [{'product': {'dataURL': 'fixture'},
                                                               'sha256': 'a' * 64}]}) + '\n')
        frozen, receipt = pin.freeze(hosts, outcomes)
        self.assertEqual(len(frozen), 2)
        self.assertEqual(frozen[1]['input_sha256'], {})
        self.assertEqual(receipt['fully_pinned_hosts'], 1)
        self.assertEqual(receipt['missing'][0]['tic'], '456')
        outcomes.write_text(outcomes.read_text() * 2)
        with self.assertRaisesRegex(ValueError, 'Duplicate outcome'):
            pin.freeze(hosts, outcomes)


if __name__ == '__main__':
    unittest.main()
