"""Cold storage preserves exact evidence, indexes, exports and concurrent work."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.discovery import archive, cadence, compression, ledger, retention
from app.discovery.api import router
from app.discovery.manager import DiscoveryManager, SHARED_OWNER

OPTIONS = dict(targets=['123'], sectors=[1], source='auto', period_min=.5,
               period_max=15., trend_days=2., mask_known=False, shared=True, survey=True)


class CompressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, EXOPLANET_WORLD_WORK_ROOT=self.temp.name, EXORELAY_WORK_ROOT=self.temp.name)
        self.env.start()
        self.manager = DiscoveryManager()
        self.owner = str(uuid4())
        self.product = {'target_name': '123', 'sequence_number': 1, 'provenance_name': 'SPOC',
                        'dataURL': 'mast:TESS/product/original_lc.fits', 'obsid': 1}
        self.job = self.manager.create(SHARED_OWNER, {**OPTIONS, 'products': [self.product]})
        self.job.update(state='complete', completed_at=time.time()-86400, stages_queued=True)
        self.folder = self.manager.directory(SHARED_OWNER, self.job['id'])
        self.result = {'tic': '123', 'selected_products': [self.product], 'star': {'radius': 1.123456789012345},
                       'curve': [[1.123456789012345, .999999999999999]] * 5000,
                       'candidates': [{'rank': 1, 'period_days': 2.123456789012345, 'depth_ppm': 1.23456789012345,
                                       'transits': 3, 'matches': [], 'vetting': {'status': 'clear'}}],
                       'known': {'checks': [{'source': 'TOI', 'status': 'checked'}], 'signals': []}}
        archive.atomic_json(self.folder/'job.json', self.job)
        archive.atomic_json(self.folder/'result-123.json', self.result)
        (self.folder/'pixels-123-1.fits').write_bytes(b'unchanged original FITS\0' * 10000)
        (self.folder/'pixel-evidence').mkdir()
        (self.folder/'pixel-evidence/original.json').write_bytes(b'{"exact":1.2345678901234567,"zero":-0.0}')
        cadence.write_curve(self.folder, '123', ['time', 'flux'], [[1.123456789012345, -0.0], [2., np.nan]])
        (self.folder/'figure.png').write_bytes(b'original PNG')
        archive.atomic_json(self.folder/'job.json', self.job)
        (self.folder/compression.ACCESS).unlink(missing_ok=True)
        ledger.sync_files(self.folder)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def pack(self, commit=lambda publish: publish()):
        return compression.pack(self.folder, commit)

    def test_round_trip_preserves_original_bytes_float64_and_accounting(self):
        originals = {p.relative_to(self.folder).as_posix(): p.read_bytes()
                     for p in self.folder.rglob('*') if p.is_file() and not p.name.startswith('.')}
        mtimes = {name: (self.folder/name).stat().st_mtime_ns for name in originals}
        before = ledger.evidence_bytes()
        saved = self.pack()
        self.assertGreater(saved['saved_bytes'], 0)
        self.assertLess(ledger.evidence_bytes(), before)
        self.assertTrue((self.folder/compression.ARCHIVE).exists())
        self.assertFalse((self.folder/'result-123.json').exists())
        self.assertFalse((self.folder/'pixels-123-1.fits').exists())
        self.assertTrue((self.folder/'curve-123.npz').exists(), 'Already-compressed arrays stay directly readable')
        self.assertTrue((self.folder/'curve-123.meta.json').exists(), 'Array integrity checks must remain enabled while cold')
        self.assertEqual((self.folder/'job.json').read_bytes(), originals['job.json'])
        compression.restore(self.folder)
        self.assertFalse((self.folder/compression.ARCHIVE).exists())
        for name, data in originals.items():
            self.assertEqual((self.folder/name).read_bytes(), data, name)
            self.assertEqual((self.folder/name).stat().st_mtime_ns, mtimes[name], name)
        values = cadence.read_curve(self.folder, '123')
        self.assertEqual(values['time'][0], 1.123456789012345)
        self.assertTrue(np.signbit(values['flux'][0]))
        self.assertTrue(np.isnan(values['flux'][1]))

    def test_shared_inodes_are_not_duplicated_or_changed(self):
        source = self.folder/'pixels-123-1.fits'
        linked = Path(self.temp.name)/'shared-original.fits'
        os.link(source, linked)
        identity, data = source.stat().st_ino, source.read_bytes()
        self.pack()
        self.assertEqual(source.stat().st_ino, identity)
        self.assertEqual(linked.stat().st_ino, identity)
        self.assertEqual(source.read_bytes(), data)
        with zipfile.ZipFile(self.folder/compression.ARCHIVE) as bundle:
            self.assertNotIn(source.name, bundle.namelist())

    def test_metadata_and_rebuilt_coverage_do_not_expand_cold_data(self):
        self.pack()
        request = {**OPTIONS, 'owner': SHARED_OWNER, 'products': [self.product]}
        self.assertEqual(ledger.covered_requests([request]), {ledger.request_key(request)})
        self.assertEqual(self.manager.read(self.owner, self.job['id'])['state'], 'complete')
        self.manager.status(self.owner, self.job['id'], detail=False)
        self.assertFalse((self.folder/'result-123.json').exists())
        ledger.reconcile()
        self.assertFalse((self.folder/'result-123.json').exists())
        self.assertEqual(ledger.covered_requests([request]), {ledger.request_key(request)})
        self.assertEqual(self.manager.status(self.owner, self.job['id'])['results'][0], self.result)
        self.assertTrue((self.folder/'result-123.json').exists())

    def test_only_detailed_user_reads_start_the_access_grace(self):
        self.manager.directory(self.owner, self.job['id'])
        self.assertFalse((self.folder/compression.ACCESS).exists())
        self.pack()
        self.job.update(operation='source', stages_queued=False)
        with patch('app.discovery.stage_policy.source_needs_retry', return_value=False):
            self.manager.completed_stages(self.job)
        self.manager.status(self.owner, self.job['id'], detail=False)
        self.assertTrue((self.folder/compression.ARCHIVE).exists())
        self.assertFalse((self.folder/compression.ACCESS).exists())
        self.manager.status(self.owner, self.job['id'], detail=True)
        self.assertFalse((self.folder/compression.ARCHIVE).exists())
        self.assertTrue((self.folder/compression.ACCESS).exists())

    def test_background_report_reads_keep_evidence_cold(self):
        data = b'{"state":"ready","exact":1.2345678901234567}'
        (self.folder/'investigation.json').write_bytes(data)
        self.pack()
        self.assertTrue(compression.stored_exists(self.folder, 'investigation.json'))
        self.assertFalse(compression.stored_exists(self.folder, 'absent.json'))
        self.assertEqual(compression.stored_bytes(self.folder, 'investigation.json'), data)
        self.assertTrue((self.folder/compression.ARCHIVE).exists())
        self.assertFalse((self.folder/'investigation.json').exists())
        self.assertFalse((self.folder/compression.ACCESS).exists())

    def test_metadata_read_survives_concurrent_restoration(self):
        self.pack()
        original_bundle = compression._bundle
        def restored_before_open(path):
            with patch.object(compression, '_bundle', original_bundle):
                compression.restore(self.folder, touch=False)
            return original_bundle(path)
        with patch.object(compression, '_bundle', side_effect=restored_before_open):
            self.assertEqual(compression.result_bytes(self.folder, 'result-123.json'),
                             (self.folder/'result-123.json').read_bytes())
        self.pack()
        with patch.object(compression, '_bundle', side_effect=restored_before_open):
            self.assertIn('result-123.json', compression.result_names(self.folder))

    def test_startup_publication_recovery_keeps_cold_evidence_compressed(self):
        from app.discovery import remote
        self.pack()
        self.assertFalse(remote.restore(self.manager, self.job))
        self.assertTrue((self.folder/compression.ARCHIVE).exists())
        self.assertFalse((self.folder/'result-123.json').exists())
        self.assertFalse((self.folder/compression.ACCESS).exists())

    def test_portable_export_restores_original_paths_and_exact_fits(self):
        data = (self.folder/'pixels-123-1.fits').read_bytes()
        self.pack()
        app = FastAPI()
        app.include_router(router(self.manager, lambda: None))
        response = TestClient(app).get(f'/discovery/{self.owner}/jobs/{self.job["id"]}/export')
        self.assertEqual(response.status_code, 200, response.text[:300] if response.status_code != 200 else '')
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            self.assertEqual(bundle.read('pixels-123-1.fits'), data)
            self.assertNotIn(compression.ARCHIVE, bundle.namelist())

    def test_recent_access_stopping_publication_and_cancelled_commit_keep_originals(self):
        (self.folder/compression.ACCESS).touch()
        self.assertIsNone(self.pack())
        (self.folder/compression.ACCESS).unlink()
        self.assertIsNone(compression.pack(self.folder, lambda publish: publish(), stopped=lambda: True))
        (self.folder/'.remote-publication.json').write_text('{}')
        self.assertIsNone(self.pack())
        (self.folder/'.remote-publication.json').unlink()
        self.assertIsNone(self.pack(lambda publish: None))
        self.assertTrue((self.folder/'result-123.json').exists())
        self.assertFalse((self.folder/compression.ARCHIVE).exists())
        self.assertEqual(list(self.folder.glob('.compressing-*')), [])

    def test_source_change_during_compression_never_deletes_or_overwrites_it(self):
        path = self.folder/'result-123.json'
        changed = b'{"changed":true}'
        def commit(publish):
            path.write_bytes(changed)
            return publish()
        self.assertIsNone(self.pack(commit))
        self.assertEqual(path.read_bytes(), changed)
        self.assertFalse((self.folder/compression.ARCHIVE).exists())

    def test_corrupt_archive_and_conflicting_loose_data_are_preserved_for_recovery(self):
        self.pack()
        archive_file = self.folder/compression.ARCHIVE
        original = archive_file.read_bytes()
        (self.folder/'result-123.json').write_bytes(b'newer data')
        with self.assertRaisesRegex(ValueError, 'changed'):
            compression.restore(self.folder)
        self.assertEqual(archive_file.read_bytes(), original)
        self.assertEqual((self.folder/'result-123.json').read_bytes(), b'newer data')
        (self.folder/'result-123.json').unlink()
        archive_file.write_bytes(b'damaged archive')
        with self.assertRaisesRegex(ValueError, 'damaged'):
            compression.restore(self.folder)
        self.assertEqual(archive_file.read_bytes(), b'damaged archive')

    def test_crash_after_bundle_publication_can_restore_untouched_originals(self):
        data = (self.folder/'result-123.json').read_bytes()
        self.pack()
        (self.folder/'result-123.json').write_bytes(data)
        compression.restore(self.folder)
        self.assertEqual((self.folder/'result-123.json').read_bytes(), data)
        self.assertTrue((self.folder/'pixels-123-1.fits').exists())
        self.assertFalse((self.folder/compression.ARCHIVE).exists())

    def test_active_descendants_protect_all_their_input_ancestors(self):
        reused = self.manager.create(SHARED_OWNER, {**OPTIONS, 'targets': ['456']})
        reused['state'] = 'complete'
        archive.atomic_json(self.manager.directory(SHARED_OWNER, reused['id'])/'job.json', reused)
        child = self.manager.create(SHARED_OWNER, {**OPTIONS, 'operation': 'source', 'parent_job': self.job['id']})
        grandchild = self.manager.create(SHARED_OWNER, {**OPTIONS, 'operation': 'followup', 'parent_job': child['id'],
                                         'checks_job': self.job['id'], 'reuse_job': reused['id']})
        protected = compression._protected(self.manager)
        self.assertTrue({self.job['id'], child['id'], grandchild['id'], reused['id']} <= protected)

    def test_existing_retention_policy_can_compact_cold_evidence(self):
        self.pack()
        self.assertTrue(retention.cached_file(self.folder/compression.ARCHIVE))
        self.assertTrue(retention.compact(self.manager, self.job))
        self.assertFalse((self.folder/compression.ARCHIVE).exists())
        result = json.loads((self.folder/'result-123.json').read_text())
        self.assertEqual(result['candidates'], self.result['candidates'])
        self.assertNotIn('curve', result)

    def test_unsafe_archive_members_are_rejected_before_any_publication(self):
        path = self.folder/compression.ARCHIVE
        for name in ('../outside.json', '/outside.json', 'job.json', 'source/run.py'):
            record = {'bytes': 2, 'sha256': hashlib.sha256(b'{}').hexdigest()}
            with zipfile.ZipFile(path, 'w') as bundle:
                bundle.writestr(name, b'{}')
                bundle.writestr(compression.MANIFEST, json.dumps({'version': 1, 'files': {name: record}}))
            with self.subTest(name=name), self.assertRaises(ValueError):
                compression.restore(self.folder)
            self.assertTrue(path.exists())

    def test_array_integrity_checks_remain_active_without_expanding_cold_metadata(self):
        self.pack()
        original = self.folder/'curve-123.npz'
        original.write_bytes(b'tampered array')
        with self.assertRaisesRegex(ValueError, 'integrity verification'):
            cadence.read_curve(self.folder, '123')
        self.assertTrue((self.folder/compression.ARCHIVE).exists())

    def test_background_rollout_is_explicit_scoped_and_stops_cleanly(self):
        self.assertFalse(compression.policy())
        archive.atomic_json(archive.root()/'compression-policy.json', {'schema': 1, 'enabled': False})
        self.assertFalse(compression.policy())
        other = self.manager.create(SHARED_OWNER, {**OPTIONS, 'targets': ['456']})
        other.update(state='complete', stages_queued=True)
        folder = self.manager.directory(SHARED_OWNER, other['id'])
        archive.atomic_json(folder/'job.json', other)
        archive.atomic_json(folder/'result-456.json', {**self.result, 'tic': '456'})
        (folder/compression.ACCESS).unlink(missing_ok=True)
        archive.atomic_json(archive.root()/'compression-policy.json', {'schema': 1, 'enabled': True, 'jobs': [self.job['id']]})
        compression.start(self.manager)
        try:
            deadline = time.monotonic()+8
            while not (self.folder/compression.ARCHIVE).exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue((self.folder/compression.ARCHIVE).exists())
            self.assertTrue((folder/'result-456.json').exists())
            self.assertFalse((folder/compression.ARCHIVE).exists())
        finally:
            self.manager.stopping.set()
            self.manager._compression_thread.join(8)
        self.assertFalse(self.manager._compression_thread.is_alive())

    def test_new_work_queued_during_compression_prevents_publication(self):
        archive.atomic_json(archive.root()/'compression-policy.json', {'schema': 1, 'enabled': True, 'jobs': [self.job['id']]})
        pack = compression.pack
        def race(directory, commit, stopped):
            def changed(publish):
                self.manager.create(SHARED_OWNER, {**OPTIONS, 'operation': 'source', 'parent_job': self.job['id']})
                return commit(publish)
            return pack(directory, changed, stopped)
        with patch.object(compression, 'pack', side_effect=race):
            compression.start(self.manager)
            try:
                status = archive.root()/'compression-status.json'
                deadline = time.monotonic()+8
                while not status.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(status.exists())
                self.assertEqual(json.loads(status.read_text())['compressed_jobs'], 0)
                self.assertTrue((self.folder/'result-123.json').exists())
                self.assertFalse((self.folder/compression.ARCHIVE).exists())
            finally:
                self.manager.stopping.set()
                self.manager._compression_thread.join(8)
