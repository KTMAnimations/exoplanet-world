"""Catalog deduplication preserves byte integrity, provenance and receipt replay."""
import hashlib
import json
import os
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.discovery import ledger, remote, remote_bundle, survey
from app.discovery.api import router
from app.discovery.archive import atomic_json, preserve_catalog, root
from app.discovery.cadence import write_curve, read_curve
from app.discovery.manager import DiscoveryManager, SHARED_OWNER
from app.discovery.remote_api import Poll


class CatalogTransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(self.base / 'server')})
        self.env.start()
        self.owner, self.device = str(uuid4()), str(uuid4())
        self.manager = DiscoveryManager()
        self.manager._legacy_reused = True
        self.protocol = remote_bundle.protocol()
        survey.control(self.manager, self.owner, 'start')
        remote.control(self.owner, self.device, True)
        app = FastAPI()
        app.include_router(router(self.manager, lambda: None))
        self.client = TestClient(app)
        self.raw = random.Random(7).randbytes(128 * 1024)
        remote_bundle._catalog_validation.clear()

    def tearDown(self):
        self.client.close()
        self.env.stop()
        self.temp.cleanup()

    def claim(self, **extra):
        self.manager.create(SHARED_OWNER, {'targets': ['123'], 'sectors': [1], 'source': 'auto',
            'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False,
            'shared': True, 'survey': True, **extra})
        return remote.poll(self.manager, self.owner, self.device,
            Poll(protocol=self.protocol, platform='darwin', name='Fixture Mac'))['assignment']

    def package(self, assignment, known=None, *, coverage=None):
        directory = self.base / 'clients' / assignment['job']['id']
        directory.mkdir(parents=True, exist_ok=True)
        with patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(self.base / 'client')}):
            raw_hash = hashlib.sha256(self.raw).hexdigest()
            raw_path = root() / 'artifacts/catalog-raw' / raw_hash
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            raw_path.write_bytes(self.raw)
            snapshot = preserve_catalog({'status': 'checked', 'rows': [], 'raw': {'sha256': raw_hash},
                                         'url': 'https://example.test/catalog'})
            result = {'tic': '123', 'candidates': [], 'known': {'checks': [snapshot], 'signals': []},
                'software': self.protocol['software'], 'options': {key: assignment['job'][key] for key in
                    ('period_min', 'period_max', 'trend_days', 'mask_known', 'source', 'sectors')}}
            if coverage is not None:
                result['initial_coverage'] = coverage
            write_curve(directory, '123', ['time', 'flux', 'flux_err'], [[1., 1., .01], [2., .99, .01]])
            atomic_json(directory / 'result-123.json', result)
            atomic_json(directory / 'outcome.json', {'state': 'complete', 'errors': {}})
            archive = directory / ('slim.zip' if known else 'full.zip')
            checksum = remote_bundle.export_bundle(directory, archive, assignment, known_catalogs=known)
        with zipfile.ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read('manifest.json'))
        return archive, checksum, manifest

    def accept(self, assignment, archive, checksum):
        return remote.accept(self.manager, self.owner, self.device, assignment['job']['id'],
                             assignment['attempt'], archive, checksum)

    def seed(self):
        first = self.claim()
        archive, checksum, manifest = self.package(first)
        self.accept(first, archive, checksum)
        known = {name: description for name, description in manifest['files'].items() if name.startswith('catalogs/')}
        return archive, known

    def test_references_reduce_upload_preserve_bytes_and_replay_exact_receipt(self):
        full, known = self.seed()
        assigned = self.claim()
        slim, checksum, manifest = self.package(assigned, known)
        self.assertEqual(manifest['schema'], 2)
        self.assertEqual(set(manifest['reused_catalogs']), set(known))
        self.assertLess(slim.stat().st_size, full.stat().st_size * .15)
        inodes = {name: remote_bundle.catalog_destination(name).stat().st_ino for name in known}
        with zipfile.ZipFile(slim) as archive:
            self.assertTrue(set(known).isdisjoint(archive.namelist()))
        self.assertTrue(self.accept(assigned, slim, checksum)['accepted'])
        self.assertTrue(self.accept(assigned, slim, checksum)['accepted'])
        self.assertEqual(inodes, {name: remote_bundle.catalog_destination(name).stat().st_ino for name in known})
        directory = self.manager.directory(SHARED_OWNER, assigned['job']['id'])
        self.assertEqual(read_curve(directory, '123')['flux'].tolist(), [1., .99])
        for name, description in known.items():
            self.assertEqual(remote_bundle.digest(remote_bundle.catalog_destination(name)), description['sha256'])
        with self.assertRaises(HTTPException) as rejected:
            self.accept(assigned, slim, 'a' * 64)
        self.assertEqual(rejected.exception.status_code, 409)

    def test_missing_or_corrupt_catalog_returns_retryable_full_transfer_without_publication(self):
        _, known = self.seed()
        assigned = self.claim()
        slim, checksum, _ = self.package(assigned, known)
        raw = next(remote_bundle.catalog_destination(name) for name in known if name.startswith('catalogs/raw/'))
        raw.unlink()
        url = f"/discovery/{self.owner}/computers/{self.device}/results/{assigned['job']['id']}"
        headers = {'content-type': 'application/zip', 'x-local-attempt': assigned['attempt'], 'x-content-sha256': checksum}
        for content in (None, b'corrupt catalog'):
            if content is not None:
                raw.write_bytes(content)
            response = self.client.post(url, content=slim.read_bytes(), headers=headers)
            self.assertEqual(response.status_code, 424)
            self.assertNotIn('remote_receipt', self.manager.read(SHARED_OWNER, assigned['job']['id']))
        full, full_checksum, _ = self.package(assigned)
        self.assertTrue(self.accept(assigned, full, full_checksum)['accepted'])
        self.assertEqual(raw.read_bytes(), self.raw)

    def test_reference_publication_recovers_after_interruption_without_copying_catalogs(self):
        _, known = self.seed()
        assigned = self.claim()
        slim, checksum, _ = self.package(assigned, known)
        with patch.object(remote_bundle, 'publish_files', side_effect=OSError('Interrupted publication')):
            with self.assertRaises(OSError):
                self.accept(assigned, slim, checksum)
        directory = self.manager.directory(SHARED_OWNER, assigned['job']['id'])
        for name in known:
            self.assertTrue((directory / '.remote-evidence' / name).samefile(remote_bundle.catalog_destination(name)))
        ledger.reconcile()
        self.assertTrue(remote.restore(self.manager, self.manager.read(SHARED_OWNER, assigned['job']['id'])))
        self.assertTrue(self.accept(assigned, slim, checksum)['accepted'])
        self.assertFalse((directory / '.remote-evidence').exists())
        self.assertEqual(ledger.reserved_bytes(), 0)

    def test_references_cannot_bypass_science_members_or_expanded_limit(self):
        _, known = self.seed()
        assigned = self.claim()
        slim, _, manifest = self.package(assigned, known)
        with zipfile.ZipFile(slim) as bundle:
            contents = {name: bundle.read(name) for name in bundle.namelist()}
        manifest['reused_catalogs'].append('outcome.json')
        contents.pop('outcome.json')
        contents['manifest.json'] = json.dumps(manifest).encode()
        with zipfile.ZipFile(slim, 'w') as bundle:
            for name, content in contents.items():
                bundle.writestr(name, content)
        with self.assertRaisesRegex(ValueError, 'Only immutable catalog'):
            self.accept(assigned, slim, remote_bundle.digest(slim))
        slim, checksum, _ = self.package(assigned, known)
        with patch.object(remote_bundle, 'JOB_BYTES', 64 * 1024):
            with self.assertRaisesRegex(ValueError, 'expanded size'):
                self.accept(assigned, slim, checksum)

    def test_server_archive_snapshot_must_match_assigned_metadata_exactly(self):
        metadata = {'checked_at': 42., 'products': [], 'stellar': {'radius': 1.}}
        assigned = self.claim(archive_metadata={'123': metadata})
        full, checksum, _ = self.package(assigned, coverage={'archive_selection': {'server_snapshot': {**metadata, 'stellar': {}}}})
        with self.assertRaisesRegex(ValueError, 'Archive lookup provenance'):
            self.accept(assigned, full, checksum)
        full, checksum, _ = self.package(assigned, coverage={'archive_selection': {'server_snapshot': metadata}})
        self.assertTrue(self.accept(assigned, full, checksum)['accepted'])
        # Existing results and local fallback searches need no server snapshot.
        assigned = self.claim(archive_metadata={'123': metadata})
        full, checksum, _ = self.package(assigned)
        self.assertTrue(self.accept(assigned, full, checksum)['accepted'])

    def test_verified_catalogs_skip_reparsing_but_rehash_bytes_on_every_upload(self):
        _, known = self.seed()
        assigned = self.claim()
        slim, checksum, _ = self.package(assigned, known)
        read = remote_bundle.read_json
        def without_catalog_parse(path):
            self.assertNotIn('/catalogs/normalized/', str(path))
            return read(path)
        with patch.object(remote_bundle, 'read_json', side_effect=without_catalog_parse), \
             patch.object(remote_bundle, 'digest', wraps=remote_bundle.digest) as hashed:
            self.assertTrue(self.accept(assigned, slim, checksum)['accepted'])
        names = {str(call.args[0]) for call in hashed.call_args_list}
        for name in known:
            self.assertTrue(any(path.endswith(name) for path in names), name)

        assigned = self.claim()
        slim, checksum, _ = self.package(assigned, known)
        normalized = next(remote_bundle.catalog_destination(name) for name in known if '/normalized/' in name)
        stat = normalized.stat()
        normalized.write_bytes(b'x' + normalized.read_bytes()[1:])
        os.utime(normalized, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        with self.assertRaises(remote_bundle.MissingCatalogs):
            self.accept(assigned, slim, checksum)
        self.assertNotIn('remote_receipt', self.manager.read(SHARED_OWNER, assigned['job']['id']))

    def test_cached_catalog_dependencies_are_required_in_every_bundle(self):
        assigned = self.claim()
        archive, _, manifest = self.package(assigned)
        with zipfile.ZipFile(archive) as bundle:
            contents = {name: bundle.read(name) for name in bundle.namelist()}
        def add_catalog(data):
            content = json.dumps(data, sort_keys=True, separators=(',', ':')).encode()
            checksum = hashlib.sha256(content).hexdigest()
            name = f'catalogs/normalized/{checksum}.json'
            contents[name] = content
            manifest['files'][name] = {'size': len(content), 'sha256': checksum}
            return name, checksum
        child, checksum = add_catalog({'rows': [1, 2, 3]})
        parent, _ = add_catalog({'snapshot_sha256': checksum})
        def validate():
            contents['manifest.json'] = json.dumps(manifest).encode()
            with zipfile.ZipFile(archive, 'w') as bundle:
                for name, content in contents.items(): bundle.writestr(name, content)
            with tempfile.TemporaryDirectory(dir=self.base) as staging:
                return remote_bundle.validate(archive, staging,
                    self.manager.read(SHARED_OWNER, assigned['job']['id']), assigned['attempt'])
        self.assertEqual(validate()['state'], 'complete')
        del contents[child]; del manifest['files'][child]
        with self.assertRaisesRegex(ValueError, 'Missing retained catalog'):
            validate()

        # A warmed byte hash must not validate a different canonical filename.
        bad_name = 'catalogs/normalized/' + 'f'*64 + '.json'
        contents[bad_name] = contents.pop(parent)
        manifest['files'][bad_name] = manifest['files'].pop(parent)
        with self.assertRaisesRegex(ValueError, 'Catalog snapshot checksum'):
            validate()


if __name__ == '__main__':
    unittest.main()
