"""Lossless archive storage: hashes always describe the original FITS bytes."""
from __future__ import annotations

import gzip
import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from .archive import ArchiveError

SEARCH_BYTES = 2 * 1024**3
FREE_BYTES = 512 * 1024**2


def held_bytes(path):
    """Disk space that only this search folder holds.

    Archive files hard-linked with the shared cache or another search take no
    extra space here, so each file counts once, and only when every link to it
    is inside this folder.
    """
    files = {}
    for item in Path(path).rglob('*'):
        try:
            if item.is_symlink() or not item.is_file():
                continue
            stat = item.stat()
        except OSError:
            continue
        key = (stat.st_dev, stat.st_ino)
        seen, size, links = files.get(key, (0, stat.st_size, stat.st_nlink))
        files[key] = (seen + 1, size, links)
    return sum(size for seen, size, links in files.values() if seen >= links)


def storage_full(path, root):
    return held_bytes(path) > SEARCH_BYTES or shutil.disk_usage(root).free < FREE_BYTES


def resolve(path):
    path = Path(path)
    compressed = path.with_name(path.name + '.gz')
    return path if path.exists() else compressed if compressed.exists() else path


def original_hash(path):
    opener = gzip.open if str(path).endswith('.gz') else open
    digest = hashlib.sha256()
    with opener(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def store(path, content):
    """Publish only after decompressing and checking the entire original."""
    path = Path(path)
    target = path.with_name(path.name + '.gz')
    target.parent.mkdir(parents=True, exist_ok=True)
    expected = hashlib.sha256(content).hexdigest()
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, suffix='.gz', dir=path.parent)
    temporary = Path(temporary)
    try:
        with os.fdopen(fd, 'wb') as raw:
            with gzip.GzipFile(filename='', mode='wb', fileobj=raw, compresslevel=6, mtime=0) as compressed:
                compressed.write(content)
            raw.flush()
            os.fsync(raw.fileno())
        if original_hash(temporary) != expected:
            raise ArchiveError('Compressed field image failed its checksum')
        os.replace(temporary, target)
        _sync_directory(path.parent)
        return target
    finally:
        temporary.unlink(missing_ok=True)


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def compact(path):
    """Retain an exact, verified compressed original before removing its duplicate.

    Called only for idle jobs under the manager lock. Interrupted publication
    leaves either the original or a complete verified compressed representation.
    """
    path = Path(path)
    if not path.is_file() or path.is_symlink() or path.suffix != '.fits':
        return False
    if path.stat().st_size > 20_000_000:
        return False  # Respect the same bounded memory limit as field retrieval.
    content = path.read_bytes()
    compressed = store(path, content)
    # Recheck the source, including changes made outside the queue manager.
    if original_hash(path) != hashlib.sha256(content).hexdigest():
        raise ArchiveError('Field image changed during compaction; original retained')
    if compressed.stat().st_size >= len(content):
        return False
    path.unlink()
    _sync_directory(path.parent)
    return True
