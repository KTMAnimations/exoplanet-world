"""The per-search storage limit counts only bytes the search itself holds."""
import os
from pathlib import Path
import sys
from unittest.mock import Mock
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.asteroids import storage
from app.asteroids.archive import ArchiveError
from app.asteroids.manager import AsteroidManager


def search(tmp_path):
    manager = AsteroidManager(root=tmp_path)
    manager.thread = Mock()
    manager.thread.is_alive.return_value = True
    owner = str(uuid4())
    job = manager.create(owner, survey=True, execution='browser')
    return manager, manager.directory(owner, job['id'])


def test_files_linked_with_the_shared_cache_do_not_count_against_a_search(tmp_path):
    manager, path = search(tmp_path)
    shared = tmp_path / '_shared' / 'fields' / 'field' / 'sources'
    shared.mkdir(parents=True)
    (shared / 'cached.fits.gz').write_bytes(b'c' * 5000)
    fields = path / 'fields' / '0000' / 'fields'
    fields.mkdir(parents=True)
    os.link(shared / 'cached.fits.gz', fields / 'cached.fits.gz')
    own = path / 'fields' / '0001' / 'fields'
    own.mkdir(parents=True)
    (own / 'fetched.fits.gz').write_bytes(b'f' * 300)
    os.link(own / 'fetched.fits.gz', path / 'fields' / '0000' / 'fetched.fits.gz')
    (path / 'fields' / 'shortcut.fits.gz').symlink_to(shared / 'cached.fits.gz')
    baseline = storage.held_bytes(path) - 300
    assert baseline == sum(p.stat().st_size for p in path.glob('*.json'))
    # Before: every link counted at full size, so shared bytes filled the search.
    assert sum(p.stat().st_size for p in path.rglob('*') if p.is_file()) >= baseline + 5000 * 2 + 300 * 2
    manager.checkpoint(path)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(storage, 'SEARCH_BYTES', baseline + 1000)
        manager.checkpoint(path)
        (own / 'more.fits.gz').write_bytes(b'm' * 1000)
        with pytest.raises(ArchiveError, match='storage limit; existing evidence is retained'):
            manager.checkpoint(path)
        # Once the shared cache drops its copy, the search holds those bytes itself.
        (own / 'more.fits.gz').unlink()
        (shared / 'cached.fits.gz').unlink()
        assert storage.held_bytes(path) == baseline + 300 + 5000
        with pytest.raises(ArchiveError):
            manager.checkpoint(path)


def test_low_server_disk_still_pauses_retrieval(tmp_path, monkeypatch):
    manager, path = search(tmp_path)
    monkeypatch.setattr(storage.shutil, 'disk_usage', lambda _: Mock(free=storage.FREE_BYTES - 1))
    with pytest.raises(ArchiveError, match='storage limit'):
        manager.checkpoint(path)
