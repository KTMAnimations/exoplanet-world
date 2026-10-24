"""Remote publication accounting stays bounded and survives journal replay."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from app.discovery import ledger, remote, remote_bundle
from app.discovery.archive import atomic_json, root
from app.discovery.limits import JOB_BYTES


class RemotePublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': self.temp.name})
        self.env.start()
        # Initialize before creating intentionally unindexed transport files.
        ledger.evidence_bytes()
        self.job = {'id': str(uuid4()), 'owner': ledger.SHARED_OWNER,
                    'shared': True, 'state': 'running'}
        self.directory = root() / 'shared' / 'jobs' / self.job['id']
        atomic_json(self.directory / 'job.json', self.job)
        self.staging = self.directory / '.remote-evidence'
        self.staging.mkdir()
        self.historical = root() / 'artifacts' / 'source' / 'old-release.py'
        self.historical.parent.mkdir(parents=True)
        self.historical.write_bytes(b'previous source snapshot')
        ledger.track_file(self.historical)
        self.normalized = root() / 'artifacts' / 'catalog' / ('a'*64 + '.json')
        self.normalized.parent.mkdir(parents=True)
        self.normalized.write_bytes(b'{"old":true}')
        ledger.track_file(self.normalized)
        self.alias = self.normalized.with_name('retained-hardlink.json')
        self.alias.hardlink_to(self.normalized)
        ledger.track_file(self.alias)
        self.outputs = {
            'curve-123.npz': (self.directory / 'curve-123.npz', b'cadence evidence'),
            'outcome.json': (self.directory / 'outcome.json', b'{"state":"failed"}'),
            'catalogs/normalized/' + self.normalized.name: (self.normalized, b'{"new":true}'),
            'catalogs/raw/' + 'b'*64: (root() / 'artifacts' / 'catalog-raw' / ('b'*64), b'raw catalog response'),
        }
        for name, (_, content) in self.outputs.items():
            path = self.staging / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def assert_accounting(self):
        paths = {self.directory / 'job.json', self.historical, self.alias,
                 *(destination for destination, _ in self.outputs.values())}
        blocks = {(path.stat().st_dev, path.stat().st_ino): path.stat().st_size for path in paths}
        self.assertEqual(ledger.evidence_bytes(), sum(blocks.values()))
        with ledger.connection() as db:
            indexed = {row[0] for row in db.execute('SELECT path FROM files')}
        self.assertEqual(indexed, {str(path) for path in paths})
        for destination, content in self.outputs.values():
            self.assertEqual(destination.read_bytes(), content)

    def test_tracks_only_published_destinations_and_replay_counts_hardlinks_once(self):
        track = ledger.track_file
        with patch.object(ledger, 'sync_files', side_effect=AssertionError('Publication scanned evidence history')), \
             patch.object(ledger, 'track_file', wraps=track) as tracked:
            remote_bundle.publish_files(self.staging, self.directory)
            self.assertEqual({call.args[0] for call in tracked.call_args_list},
                             {destination for destination, _ in self.outputs.values()})
            self.assert_accounting()
            first_size = ledger.evidence_bytes()
            remote_bundle.publish_files(self.staging, self.directory)
            self.assert_accounting()
            self.assertEqual(ledger.evidence_bytes(), first_size)

    def test_replay_repairs_crash_after_replace_before_index_update(self):
        with patch.object(ledger, 'track_file', side_effect=OSError('Crash before index commit')):
            with self.assertRaisesRegex(OSError, 'Crash before index commit'):
                remote_bundle.publish_files(self.staging, self.directory)
        with patch.object(ledger, 'sync_files', side_effect=AssertionError('Publication scanned evidence history')):
            remote_bundle.publish_files(self.staging, self.directory)
        self.assert_accounting()

    def test_identical_remote_cadences_reuse_storage_and_replay_exactly(self):
        primary = self.directory / 'curve-123.npz'
        enhanced = self.directory / 'curve-123-enhanced.npz'
        content = self.outputs['curve-123.npz'][1]
        self.outputs[enhanced.name] = (enhanced, content)
        (self.staging / enhanced.name).write_bytes(content)
        for _ in range(2):
            remote_bundle.publish_files(self.staging, self.directory)
            self.assertTrue(primary.samefile(enhanced))
            self.assert_accounting()

    def test_recovery_drops_reconciled_staging_without_rescanning_shared_artifacts(self):
        completed = {**self.job, 'state': 'failed'}
        journal = self.directory / '.remote-publication.json'
        atomic_json(journal, {'job': completed})
        # Simulate the normal startup index rebuild after interrupted publication.
        ledger.reconcile()
        ledger.reserve(self.job['id'], JOB_BYTES, 10*JOB_BYTES)
        manager = Mock()
        manager.directory.return_value = self.directory
        original_rglob = Path.rglob

        def bounded_rglob(folder, pattern):
            self.assertIn(folder, (self.staging, self.directory), 'Recovery scanned unrelated historical evidence')
            return original_rglob(folder, pattern)

        with patch.object(Path, 'rglob', bounded_rglob), \
             patch.object(ledger, 'sync_files', wraps=ledger.sync_files) as sync:
            self.assertEqual(remote.recover_publication(manager, self.job), completed)
            sync.assert_called_once_with(self.directory)
        self.assertFalse(journal.exists())
        self.assertFalse(self.staging.exists())
        self.assertEqual(ledger.reserved_bytes(), 0)
        self.assert_accounting()
        self.assertEqual(remote.recover_publication(manager, completed), completed)
        self.assert_accounting()


if __name__ == '__main__':
    unittest.main()
