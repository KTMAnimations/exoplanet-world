"""Historical input expiry preserves reports, current work and recovery safety."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.discovery import archive, compression, history_storage as storage, ledger, retention
from app.discovery.api import router
from app.discovery.manager import DiscoveryManager, SHARED_OWNER


class HistoryStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, EXOPLANET_WORLD_WORK_ROOT=self.temp.name, EXORELAY_WORK_ROOT=self.temp.name)
        self.env.start()
        self.manager = DiscoveryManager()
        self.inv = str(uuid4())

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def job(self, **updates):
        job = dict(id=str(uuid4()), owner=SHARED_OWNER, shared=True, survey=True,
                   operation='investigate', investigation_id=self.inv, state='complete',
                   targets=['123'], sectors=[1], source='auto', created_at=time.time()-4*86400,
                   completed_at=time.time()-3*86400, source_hash='a'*64, rank=1,
                   period_min=.5, period_max=15., trend_days=2., mask_known=False, stages_queued=True)
        job.update(updates)
        folder = self.manager.directory(job['owner'], job['id'], restore=False)
        archive.atomic_json(folder/'job.json', job)
        # Exact producer bytes, including floating precision and source references.
        for name in ('investigation.json', 'dossier.json', 'original-result.json', 'result-123.json'):
            (folder/name).write_bytes(b'{"tic":"123","candidates":[],"exact":1.2345678901234567,"zero":-0.0}')
        (folder/'figure-123-source-1.png').write_bytes(b'original scientific figure')
        (folder/'pixels-123-1.fits').write_bytes(b'original pixels '*10000)
        (folder/'curve-123.npz').write_bytes(b'photometry '*10000)
        (folder/'curve-123.meta.json').write_bytes(b'{"sha256":"original-input-identity"}')
        source = folder/'investigation-source/app/discovery/exact.py'
        source.parent.mkdir(parents=True)
        source.write_bytes(b'original wrapper\n'*5000)
        ledger.sync_files(folder)
        return job, folder

    def record(self, jobs, **updates):
        record = dict(id=self.inv, shared=True, automatic=True, state='needs_followup',
                      source_hash='a'*64, job_id=jobs[-1]['id'], source_job=None, parent_job=None,
                      history=[{'job_id': j['id'], 'source_hash': j['source_hash']} for j in jobs])
        record.update(updates)
        archive.atomic_json(archive.root()/'shared/investigations'/f'{self.inv}.json', record)

    def enable(self, **updates):
        archive.atomic_json(archive.root()/'detail-cache-policy.json',
                            dict(schema=1, enabled=True, history_enabled=True, **updates))

    def test_exact_reports_figures_sources_and_input_hashes_survive(self):
        job, folder = self.job()
        preserved = {p.name: p.read_bytes() for p in folder.glob('*') if p.suffix in {'.json', '.png'} and p.name != 'job.json'}
        raw_hash = hashlib.sha256((folder/'pixels-123-1.fits').read_bytes()).hexdigest()
        self.assertIsNotNone(storage.compact(folder, lambda publish: publish()))
        for name, content in preserved.items():
            self.assertEqual((folder/name).read_bytes(), content, name)
        self.assertFalse((folder/'pixels-123-1.fits').exists())
        self.assertFalse((folder/'curve-123.npz').exists())
        self.assertTrue((folder/'investigation-source/app/discovery/exact.py').exists())
        receipt = json.loads((folder/storage.RECEIPT).read_text())
        self.assertEqual(receipt['removed']['pixels-123-1.fits']['sha256'], raw_hash)
        self.assertTrue(storage.compacted(self.manager.read(SHARED_OWNER, job['id'])))
        self.assertIsNone(storage.compact(folder, lambda publish: publish()))

    def test_cold_archive_is_filtered_without_restoration_and_report_bytes_match(self):
        _, folder = self.job()
        before = (folder/'investigation.json').read_bytes()
        self.assertIsNotNone(compression.pack(folder, lambda publish: publish()))
        with patch.object(compression, 'restore', side_effect=AssertionError('No bulk restoration')):
            self.assertIsNotNone(storage.compact(folder, lambda publish: publish()))
        self.assertEqual(compression.stored_bytes(folder, 'investigation.json'), before)
        with zipfile.ZipFile(folder/compression.ARCHIVE) as bundle:
            self.assertNotIn('pixels-123-1.fits', bundle.namelist())
            self.assertIn('original-result.json', bundle.namelist())
        compression.restore(folder)
        self.assertFalse((folder/'pixels-123-1.fits').exists())
        self.assertEqual((folder/'investigation.json').read_bytes(), before)

    def test_shared_inputs_are_unlinked_only_from_old_attempt(self):
        _, old = self.job(); _, current = self.job()
        (current/'pixels-123-1.fits').unlink()
        os.link(old/'pixels-123-1.fits', current/'pixels-123-1.fits')
        before = (current/'pixels-123-1.fits').read_bytes()
        storage.compact(old, lambda publish: publish())
        self.assertEqual((current/'pixels-123-1.fits').read_bytes(), before)

    def test_interruption_after_archive_publish_resumes_and_keeps_removed_hashes(self):
        job, folder = self.job()
        compression.pack(folder, lambda publish: publish())
        unlink = Path.unlink
        def fail(path, *args, **kwargs):
            if path.suffix == '.npz':
                raise OSError('interrupted removal')
            return unlink(path, *args, **kwargs)
        with patch.object(Path, 'unlink', fail), self.assertRaises(OSError):
            storage.compact(folder, lambda publish: publish())
        self.assertFalse(storage.compacted(self.manager.read(SHARED_OWNER, job['id'])))
        self.assertIsNotNone(storage.compact(folder, lambda publish: publish()))
        receipt = json.loads((folder/storage.RECEIPT).read_text())
        self.assertIn('pixels-123-1.fits', receipt['removed'])
        self.assertIn('curve-123.npz', receipt['removed'])
        self.assertTrue(compression.stored_exists(folder, 'investigation.json'))

    def test_cold_storage_keeps_recovery_journal_loose(self):
        _, folder = self.job()
        storage.compact(folder, lambda publish: publish())
        before = (folder/storage.RECEIPT).read_bytes()
        compression.pack(folder, lambda publish: publish())
        self.assertEqual((folder/storage.RECEIPT).read_bytes(), before)

    def test_resume_recovers_a_legacy_bundled_journal_without_conflicting_copies(self):
        _, folder = self.job()
        compression.pack(folder, lambda publish: publish())
        packed = folder/compression.ARCHIVE
        receipt = {'schema': 1, 'state': 'compacting', 'removed': {'earlier.fits': {'sha256': 'f'*64, 'bytes': 42}}}
        data = json.dumps(receipt).encode()
        with zipfile.ZipFile(packed) as source:
            manifest = compression._manifest(source)
            members = {name: source.read(name) for name in manifest}
        members[storage.RECEIPT] = data
        manifest[storage.RECEIPT] = {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}
        with zipfile.ZipFile(packed, 'w', compression=zipfile.ZIP_DEFLATED) as target:
            for name, content in members.items():
                target.writestr(name, content)
            target.writestr(compression.MANIFEST, json.dumps({'version': 1, 'files': manifest}))
        storage.compact(folder, lambda publish: publish())
        self.assertIn('earlier.fits', json.loads((folder/storage.RECEIPT).read_text())['removed'])
        compression.restore(folder)
        self.assertTrue((folder/'investigation.json').exists())

    def test_corrupt_archive_aborts_before_deletion(self):
        _, folder = self.job()
        compression.pack(folder, lambda publish: publish())
        with zipfile.ZipFile(folder/compression.ARCHIVE, 'a') as bundle:
            # A forged extra member violates the retained signed manifest.
            bundle.writestr('unexpected.json', '{}')
        original = (folder/compression.ARCHIVE).read_bytes()
        with self.assertRaises(ValueError):
            storage.compact(folder, lambda publish: publish())
        self.assertEqual((folder/compression.ARCHIVE).read_bytes(), original)
        self.assertTrue((folder/'curve-123.npz').exists())

    def test_changed_file_recent_open_and_foreign_paths_abort_safely(self):
        _, folder = self.job()
        def changed_before_commit(publish):
            (folder/'pixels-123-1.fits').write_bytes(b'newer bytes')
            return publish()
        self.assertIsNone(storage.compact(folder, changed_before_commit))
        self.assertEqual((folder/'pixels-123-1.fits').read_bytes(), b'newer bytes')
        (folder/compression.ACCESS).touch()
        self.assertIsNone(storage.compact(folder, lambda publish: publish()))
        (folder/compression.ACCESS).unlink()
        (folder/'linked-input.fits').symlink_to(folder/'pixels-123-1.fits')
        with self.assertRaises(ValueError):
            storage.compact(folder, lambda publish: publish())
        _, private = self.job(owner=str(uuid4()), shared=False)
        self.assertIsNone(storage.compact(private, lambda publish: publish()))

    def test_missing_or_unreadable_investigation_metadata_fails_closed(self):
        old, folder = self.job(); latest, _ = self.job()
        self.enable()
        storage.maintain(self.manager)
        self.assertTrue((folder/'pixels-123-1.fits').exists())
        path = archive.root()/'shared/investigations'/f'{self.inv}.json'
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text('{invalid')
        with self.assertRaises(ValueError):
            storage.maintain(self.manager)
        self.assertTrue((folder/'pixels-123-1.fits').exists())

    def test_current_fallback_reusable_active_dependencies_and_notes_are_protected(self):
        old, _ = self.job(source_hash='old')
        reusable, _ = self.job()
        complete, _ = self.job(source_hash='new')
        failed, _ = self.job(state='failed', source_hash='new')
        self.record([old, reusable, complete, failed])
        profile = storage.profile(self.manager)
        self.assertEqual(profile['candidates'], {old['id']})
        active, folder = self.job(state='running', reuse_job=old['id'])
        self.assertNotIn(old['id'], storage.profile(self.manager)['candidates'])
        active['state'] = 'complete'; archive.atomic_json(folder/'job.json', active)
        review = archive.root()/'surveys'/str(uuid4())/'reviews'/f'{old["id"]}.json'
        archive.atomic_json(review, {'1': {'notes': 'Keep these measurements'}})
        self.assertNotIn(old['id'], storage.profile(self.manager)['candidates'])

    def test_user_requested_and_unknown_investigations_are_not_expired(self):
        old, _ = self.job(); latest, _ = self.job()
        self.assertEqual(storage.profile(self.manager)['candidates'], set())
        self.record([old, latest], user_requested=True)
        self.assertEqual(storage.profile(self.manager)['candidates'], set())

    def test_policy_gate_grace_and_live_pin_at_commit_prevent_deletion(self):
        old, folder = self.job(); latest, _ = self.job()
        self.record([old, latest])
        storage.maintain(self.manager)
        self.assertTrue((folder/'pixels-123-1.fits').exists())
        self.enable(history_jobs=[old['id']])
        compact = storage.compact
        def pinned_during_staging(directory, commit, stopped):
            def before_commit(publish):
                retention.pin(self.manager, old)
                return commit(publish)
            return compact(directory, before_commit, stopped)
        with patch.object(storage, 'compact', pinned_during_staging):
            storage.maintain(self.manager)
        self.assertTrue((folder/'pixels-123-1.fits').exists())
        retention.pin(self.manager, old, keep=False)
        old.update(completed_at=time.time()); archive.atomic_json(folder/'job.json', old)
        storage.maintain(self.manager)
        self.assertTrue((folder/'pixels-123-1.fits').exists())

    def test_source_dedup_preserves_bytes_and_versions_and_counts_once(self):
        _, first = self.job(); _, second = self.job()
        source = Path('investigation-source/app/discovery/exact.py')
        before = (first/source).read_bytes()
        storage.share_sources(first, lambda publish: publish())
        storage.share_sources(second, lambda publish: publish())
        self.assertTrue((first/source).samefile(second/source))
        self.assertEqual((first/source).read_bytes(), before)
        _, third = self.job(); (third/source).write_bytes(b'different source revision')
        storage.share_sources(third, lambda publish: publish())
        self.assertFalse((first/source).samefile(third/source))
        with ledger.connection() as db:
            indexed = db.execute('SELECT SUM(size) FROM blocks').fetchone()[0]
        self.assertEqual(ledger.evidence_bytes(), indexed)

    def test_old_parent_can_expire_only_after_historical_child_is_compacted(self):
        parent, folder = self.job(operation='search', investigation_id=None)
        old, old_folder = self.job(parent_job=parent['id'])
        self.assertFalse(retention.compact(self.manager, parent))
        storage.compact(old_folder, lambda publish: publish())
        self.assertTrue(retention.compact(self.manager, parent))
        self.assertTrue(retention.expired(self.manager.read(SHARED_OWNER, parent['id'])))

    def test_readable_report_summary_export_never_claims_complete_reproduction(self):
        job, folder = self.job()
        storage.compact(folder, lambda publish: publish())
        app = FastAPI(); app.include_router(router(self.manager, lambda: None))
        client = TestClient(app); url = f'/discovery/{SHARED_OWNER}/jobs/{job["id"]}/export'
        response = client.get(url)
        self.assertEqual(response.status_code, 409)
        self.assertIn('reports only', response.json()['detail'])
        response = client.get(url+'?summary=true')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['job']['investigation']['exact'], 1.2345678901234567)

    def test_current_and_historical_report_contents_survive_maintenance(self):
        old, folder = self.job(); latest, current = self.job()
        self.record([old, latest]); self.enable()
        before = {p.relative_to(current): p.read_bytes() for p in current.rglob('*') if p.is_file() and p.name != 'job.json'}
        storage.maintain(self.manager)
        self.assertFalse((folder/'pixels-123-1.fits').exists())
        self.assertTrue((folder/'figure-123-source-1.png').exists())
        for name, content in before.items():
            self.assertEqual((current/name).read_bytes(), content)
        self.assertFalse(storage.compacted(self.manager.read(SHARED_OWNER, latest['id'])))

    def test_maintenance_does_not_rewrite_screening_records_without_copied_sources(self):
        job, folder = self.job(operation='search', investigation_id=None)
        (folder/'investigation-source/app/discovery/exact.py').unlink()
        ledger.sync_files(folder)
        before = (folder/'job.json').read_bytes()
        self.enable(); storage.maintain(self.manager)
        self.assertEqual((folder/'job.json').read_bytes(), before)
        progress = json.loads((archive.root()/'history-storage-status.json').read_text())
        self.assertEqual(progress['total_jobs'], 0)

    def test_rebuild_cache_is_bounded_and_restored_after_success_and_failure(self):
        self.job()
        with ledger.connection() as db:
            original = db.execute('PRAGMA cache_size').fetchone()[0]
            rebuild = ledger._reconcile_rows
            def check(connection, base):
                self.assertEqual(connection.execute('PRAGMA cache_size').fetchone()[0], -262144)
                return rebuild(connection, base)
            with patch.object(ledger, '_reconcile_rows', side_effect=check):
                ledger._reconcile(db, archive.root())
            self.assertEqual(db.execute('PRAGMA cache_size').fetchone()[0], original)
            with patch.object(ledger, '_reconcile_rows', side_effect=OSError('interrupted')), self.assertRaises(OSError):
                ledger._reconcile(db, archive.root())
            self.assertEqual(db.execute('PRAGMA cache_size').fetchone()[0], original)


if __name__ == '__main__':
    unittest.main()
