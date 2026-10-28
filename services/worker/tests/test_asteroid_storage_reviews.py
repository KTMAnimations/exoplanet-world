from pathlib import Path
import gzip
import hashlib
import sys
from uuid import uuid4

import numpy as np
import pytest
from astropy.io import fits

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.asteroids import storage, fields
from app.asteroids.archive import ArchiveError
from app.asteroids.manager import AsteroidManager
from app.rubin.storage import atomic_json, read_json


def test_exact_fits_roundtrip_hash_pixels_and_header(tmp_path):
    path = tmp_path / 'science.fits'
    data = np.arange(40000, dtype=np.float32).reshape(200, 200)
    data[0, 0] = np.nan
    fits.PrimaryHDU(data, header=fits.Header({'EXPTIME': 60})).writeto(path)
    original = path.read_bytes()
    assert storage.compact(path)
    packed = storage.resolve(path)
    assert not path.exists() and packed.suffix == '.gz'
    assert gzip.decompress(packed.read_bytes()) == original
    assert storage.original_hash(packed) == hashlib.sha256(original).hexdigest()
    with fits.open(packed) as hdus:
        np.testing.assert_array_equal(hdus[0].data, data)
        assert hdus[0].header['EXPTIME'] == 60
    assert not storage.compact(path)


def test_compaction_failure_preserves_original(tmp_path, monkeypatch):
    path = tmp_path / 'science.fits'; path.write_bytes(b'original' * 1000)
    monkeypatch.setattr(storage.os, 'replace', lambda *a: (_ for _ in ()).throw(OSError('interrupted')))
    with pytest.raises(OSError): storage.compact(path)
    assert path.read_bytes() == b'original' * 1000
    assert list(tmp_path.iterdir()) == [path]


def test_compressed_field_cache_preserves_receipts_and_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(fields, 'download', lambda *a, **k: b'FITS-original' * 1000)
    url = 'https://datalab.noirlab.edu/svc/cutout?extn=1&siaRef=example'
    search = {'ra': 12., 'dec': 3.}
    path, receipt = fields.fetch(url, search, tmp_path)
    monkeypatch.setattr(fields, 'download', lambda *a, **k: pytest.fail('Unexpected redownload'))
    assert fields.fetch(url, search, tmp_path) == (path, receipt)
    assert receipt['sha256'] == hashlib.sha256(b'FITS-original' * 1000).hexdigest()
    path.write_bytes(gzip.compress(b'changed'))
    with pytest.raises(ArchiveError, match='checksum'): fields.fetch(url, search, tmp_path)


def test_revision_history_legacy_attribution_and_retry_idempotence(tmp_path):
    owner, job = str(uuid4()), str(uuid4()); track = 'a' * 20
    m = AsteroidManager(root=tmp_path); path = m.directory(owner, job)
    atomic_json(path/'job.json', {'id': job, 'state': 'ready'})
    atomic_json(path/'result.json', {'tracks': [{'id': track}]})
    legacy = {'decision': 'keep', 'updated_at': '2026-01-01T00:00:00Z'}
    atomic_json(path/'reviews.json', {track: legacy})
    review = m.review(owner, job, track, 'artifact', observer_code='RVBA', reviewer_id=owner)
    assert review['history'] == [legacy]
    assert review['observer_code'] == 'RVBA' and review['reviewer_id'] == owner
    assert m.review(owner, job, track, 'artifact', observer_code='RVBA', reviewer_id=owner) == review
    revised = m.review(owner, job, track, 'unsure', observer_code='RVBA', reviewer_id=owner)
    assert len(revised['history']) == 2
    assert revised['history'][-1]['observer_code'] == 'RVBA'
    assert read_json(path/'reviews.json')[track] == revised
    with pytest.raises(ArchiveError, match='authenticated'):
        m.review(owner, job, track, 'keep', observer_code='RVBA', reviewer_id=str(uuid4()))
    with pytest.raises(ArchiveError, match='observer code'):
        m.review(owner, job, track, 'keep', observer_code='', reviewer_id=owner)


def test_compaction_waits_for_observations_and_active_search(tmp_path):
    m = AsteroidManager(root=tmp_path); path = m.directory(str(uuid4()), str(uuid4()))
    atomic_json(path/'job.json', {'state': 'ready'})
    original = path/'fields'/'one.fits'; original.parent.mkdir(); original.write_bytes(b'zeros' * 1000)
    m.observations_busy = lambda: True; m._compact_idle([path/'job.json']); assert original.exists()
    m.observations_busy = lambda: False; m.active_paths.add(path)
    m._compact_idle([path/'job.json']); assert original.exists()
    m.active_paths.clear(); m._compact_idle([path/'job.json'])
    assert not original.exists() and storage.resolve(original).exists()
