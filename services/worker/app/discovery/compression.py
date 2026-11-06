"""Lossless cold evidence bundles; metadata and shared inodes remain directly readable."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile
from threading import Thread, get_native_id
import time
import zipfile

ARCHIVE = 'evidence-compressed.zip'
MANIFEST = '.storage-manifest.json'
ACCESS = '.evidence-access'
SUFFIXES = {'.json', '.fits', '.csv', '.bsp', '.npy'}
MAX_BYTES = 256 * 1024**2
MAX_FILES = 4096
GRACE = 900
TERMINAL = {'complete', 'failed', 'cancelled'}


def policy():
    from .archive import root
    try:
        value = json.loads((root() / 'compression-policy.json').read_text())
        if (not isinstance(value, dict) or value.get('schema') != 1 or value.get('enabled') is not True
                or ('jobs' in value and (not isinstance(value['jobs'], list) or not all(isinstance(job, str) for job in value['jobs'])))):
            return {}
        return value
    except (OSError, ValueError):
        return {}


def _safe(name):
    if not isinstance(name, str):
        return False
    path = PurePosixPath(name)
    return (0 < len(name) < 512 and not path.is_absolute()
            and '\\' not in name and not any(ord(c) < 32 for c in name)
            and all(part and part not in {'.', '..'} and not part.startswith('.') for part in name.split('/'))
            and name != 'job.json' and path.suffix in SUFFIXES)


@contextmanager
def _lock(directory, blocking=True):
    import fcntl
    with (directory / '.compression.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


def _hash(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(65536), b''):
        digest.update(chunk)
    return digest.hexdigest()


def _manifest(bundle):
    entries = bundle.infolist()
    names = [entry.filename for entry in entries]
    if (len(names) > MAX_FILES + 1 or len(names) != len(set(names)) or MANIFEST not in names
            or bundle.getinfo(MANIFEST).file_size > 2 * 1024**2
            or sum(entry.file_size for entry in entries) > MAX_BYTES + 2 * 1024**2):
        raise ValueError('Invalid compressed Discovery evidence.')
    manifest = json.loads(bundle.read(MANIFEST))
    if not isinstance(manifest, dict):
        raise ValueError('Invalid compressed Discovery manifest.')
    files = manifest.get('files')
    if manifest.get('version') != 1 or not isinstance(files, dict) or set(files) != set(names) - {MANIFEST}:
        raise ValueError('Invalid compressed Discovery manifest.')
    for name, record in files.items():
        info = bundle.getinfo(name)
        if (not _safe(name) or info.is_dir() or info.flag_bits & 1
                or stat.S_IFMT(info.external_attr >> 16) not in {0, stat.S_IFREG}
                or not isinstance(record, dict) or record.get('bytes') != info.file_size
                or not isinstance(record.get('sha256'), str) or len(record['sha256']) != 64
                or not isinstance(record.get('mode', 0o640), int)
                or ('mtime_ns' in record and (not isinstance(record['mtime_ns'], int) or not 0 <= record['mtime_ns'] < 2**63))):
            raise ValueError('Invalid file in compressed Discovery evidence.')
    return files


@contextmanager
def _bundle(path):
    try:
        with zipfile.ZipFile(path) as bundle:
            yield bundle
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ValueError('Saved Discovery evidence is damaged. Its compressed original was preserved.') from exc


def result_names(directory):
    directory = Path(directory)
    names = {path.name for path in directory.glob('result-*.json')}
    archive = directory / ARCHIVE
    if archive.exists():
        try:
            with _bundle(archive) as bundle:
                names.update(name for name in _manifest(bundle)
                             if '/' not in name and name.startswith('result-') and name.endswith('.json'))
        except FileNotFoundError:
            # Restoration publishes every original before removing the bundle.
            names.update(path.name for path in directory.glob('result-*.json'))
    return sorted(names)


def stored_bytes(directory, name):
    """Read exact producer bytes for hashes and indexes without restoring all evidence."""
    if not _safe(name) or '/' in name:
        raise ValueError('Invalid Discovery result name.')
    directory = Path(directory)
    try:
        return (directory / name).read_bytes()
    except FileNotFoundError:
        try:
            with _bundle(directory / ARCHIVE) as bundle:
                files = _manifest(bundle)
                if name not in files:
                    raise FileNotFoundError(directory / name)
                data = bundle.read(name)
                if hashlib.sha256(data).hexdigest() != files[name]['sha256']:
                    raise ValueError('Compressed Discovery checksum mismatch.')
                return data
        except FileNotFoundError:
            return (directory / name).read_bytes()


def stored_exists(directory, name):
    if not _safe(name) or '/' in name:
        raise ValueError('Invalid Discovery result name.')
    directory = Path(directory)
    if (directory / name).exists():
        return True
    archive = directory / ARCHIVE
    if not archive.exists():
        return False
    try:
        with _bundle(archive) as bundle:
            return name in _manifest(bundle)
    except FileNotFoundError:
        return (directory / name).exists()


def result_bytes(directory, name):
    if not name.startswith('result-'):
        raise ValueError('Invalid Discovery result name.')
    return stored_bytes(directory, name)


def result_documents(directory):
    """Rebuild indexes without expanding cold arrays, FITS or other evidence."""
    for name in result_names(directory):
        yield name, json.loads(result_bytes(directory, name))


def restore(directory, touch=True):
    """Publish original bytes and names before removing their verified bundle."""
    directory = Path(directory)
    archive = directory / ARCHIVE
    if not directory.exists():
        return
    if archive.exists():
        from .limits import CapacityError, FREE_BYTES
        with _lock(directory):
            if archive.exists():
                with _bundle(archive) as bundle:
                    files = _manifest(bundle)
                    if shutil.disk_usage(directory).free < FREE_BYTES + sum(record['bytes'] for record in files.values()):
                        raise CapacityError('Free more disk space to open the saved Discovery evidence.')
                    with tempfile.TemporaryDirectory(prefix='.restore-', dir=directory) as temp:
                        staged = []
                        for name, record in files.items():
                            target = directory / name
                            if target.is_symlink() or any(p.is_symlink() for p in target.parents if p.is_relative_to(directory)):
                                raise ValueError('Invalid Discovery evidence path.')
                            if target.exists():
                                with target.open('rb') as stream:
                                    if _hash(stream) != record['sha256']:
                                        raise ValueError('Saved Discovery evidence changed. Its compressed original was preserved.')
                                continue
                            path = Path(temp) / name
                            path.parent.mkdir(parents=True, exist_ok=True)
                            with bundle.open(name) as source, path.open('xb') as output:
                                shutil.copyfileobj(source, output, 65536)
                                output.flush()
                                os.fsync(output.fileno())
                            with path.open('rb') as stream:
                                if _hash(stream) != record['sha256']:
                                    raise ValueError('Compressed Discovery checksum mismatch.')
                            path.chmod(record.get('mode', 0o640) & 0o777)
                            if 'mtime_ns' in record:
                                os.utime(path, ns=(record['mtime_ns'], record['mtime_ns']))
                                with path.open('rb') as stream:
                                    os.fsync(stream.fileno())
                            staged.append((path, target))
                        # Every member has passed its original SHA-256 before any publication.
                        for source, target in staged:
                            target.parent.mkdir(parents=True, exist_ok=True)
                            source.replace(target)
                        parents = {directory}
                        for _, target in staged:
                            parents.update(parent for parent in target.parents if parent.is_relative_to(directory))
                        for parent in sorted(parents, key=lambda p: len(p.parts), reverse=True):
                            _sync_directory(parent)
                        _sync_directory(directory)
                archive.unlink()
                from .ledger import track_files
                track_files([directory / name for name in files] + [archive])
    if touch:
        try:
            (directory / ACCESS).touch()
        except OSError:
            logging.debug('Could not timestamp Discovery evidence access', exc_info=True)


def _sync_directory(directory):
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _recent(directory):
    try:
        return (directory / ACCESS).stat().st_mtime > time.time() - GRACE
    except FileNotFoundError:
        return False


def pack(directory, commit, stopped=lambda: False):
    """Build/verify outside the manager lock; commit rechecks live eligibility."""
    directory = Path(directory)
    if (directory / ARCHIVE).exists() or (directory / '.remote-publication.json').exists() or _recent(directory):
        return None
    files, total = {}, 0
    for path in sorted(directory.rglob('*')):
        name = path.relative_to(directory).as_posix()
        if not _safe(name) or name == 'history-storage.json' or name.endswith('.meta.json') or path.is_symlink() or not path.is_file():
            continue
        info = path.stat()
        # A private archive must never duplicate storage already shared by hard links.
        if info.st_nlink != 1 or total + info.st_size > MAX_BYTES or len(files) >= MAX_FILES:
            continue
        files[name] = (path, info)
        total += info.st_size
    if not files or sum(info.st_blocks * 512 for _, info in files.values()) < 16384:
        return None
    from .limits import FREE_BYTES
    if shutil.disk_usage(directory).free < FREE_BYTES + total:
        return None
    fd, temporary = tempfile.mkstemp(prefix='.compressing-', dir=directory)
    os.close(fd)
    temporary = Path(temporary)
    records = {}
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
            for name, (path, info) in files.items():
                digest = hashlib.sha256()
                with path.open('rb') as source, bundle.open(name, 'w') as output:
                    while chunk := source.read(65536):
                        if stopped():
                            return None
                        digest.update(chunk)
                        output.write(chunk)
                records[name] = {'bytes': info.st_size, 'sha256': digest.hexdigest(),
                                 'mode': stat.S_IMODE(info.st_mode), 'mtime_ns': info.st_mtime_ns}
            bundle.writestr(MANIFEST, json.dumps({'version': 1, 'files': records}, separators=(',', ':')))
        with temporary.open('rb') as stream:
            os.fsync(stream.fileno())
        with _bundle(temporary) as bundle:
            for name, record in _manifest(bundle).items():
                with bundle.open(name) as stream:
                    if _hash(stream) != record['sha256']:
                        raise ValueError('Compressed Discovery verification failed; original files retained.')
        allocated = sum(info.st_blocks * 512 for _, info in files.values())
        packed = temporary.stat().st_blocks * 512
        if allocated - packed < 8192:
            return None

        def publish():
            with _lock(directory, blocking=False):
                if ((directory / ARCHIVE).exists() or (directory / '.remote-publication.json').exists()
                        or _recent(directory) or stopped()):
                    return None
                for path, original in files.values():
                    current = path.stat()
                    if ((current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_nlink)
                            != (original.st_dev, original.st_ino, original.st_size, original.st_mtime_ns, 1)):
                        return None
                temporary.chmod(0o640)
                temporary.replace(directory / ARCHIVE)
                _sync_directory(directory)
                for path, _ in files.values():
                    path.unlink()
                _sync_directory(directory)
                from .ledger import track_files
                track_files([path for path, _ in files.values()] + [directory / ARCHIVE])
                return {'saved_bytes': allocated - packed, 'input_bytes': total, 'archive_bytes': (directory / ARCHIVE).stat().st_size}
        return commit(publish)
    finally:
        temporary.unlink(missing_ok=True)


def _protected(manager):
    from . import ledger
    protected = set()
    queue = [row['data'] for row in ledger.jobs(state={'queued', 'running', 'paused'})]
    while queue:
        job = queue.pop()
        if job['id'] in protected:
            continue
        protected.add(job['id'])
        for field in ('parent_job', 'checks_job', 'recheck_basis', 'source_job', 'reuse_job'):
            if job.get(field) and job[field] not in protected:
                try:
                    queue.append(manager.read(job['owner'], job[field]))
                except FileNotFoundError:
                    pass
    return protected


def start(manager):
    """One low-priority writer, paused for foreground reductions and recent views."""
    from . import ledger
    from .archive import atomic_json, root

    def run():
        if os.uname().sysname == 'Linux':
            os.setpriority(os.PRIO_PROCESS, get_native_id(), 10)
        while not manager.stopping.is_set():
            configuration = policy()
            if not configuration:
                manager.stopping.wait(5)
                continue
            from .history_storage import maintain as maintain_history, policy as history_policy
            history_configuration = history_policy()
            maintain_history(manager, manager.stopping.is_set)
            report = {'state': 'running', 'visited': 0, 'compressed_jobs': 0, 'saved_bytes': 0, 'input_bytes': 0, 'archive_bytes': 0, 'errors': 0}
            with ledger.connection() as db:
                candidates = [dict(row) for row in db.execute("""SELECT id,owner,path FROM jobs j
                    WHERE state IN ('complete','failed','cancelled')
                    ORDER BY (SELECT size FROM files WHERE path=substr(j.path,1,length(j.path)-8)
                        ||'result-'||json_extract(j.payload,'$.targets[0]')||'.json') DESC,created,id""")]
            if configuration.get('jobs') is not None:
                candidates = [row for row in candidates if row['id'] in configuration['jobs']]
            report['total_jobs'] = len(candidates)
            protection_epoch, protected = None, set()
            for row in candidates:
                while manager.busy() and not manager.stopping.wait(5):
                    pass
                if manager.stopping.is_set():
                    return
                if policy() != configuration or history_policy() != history_configuration:
                    break
                try:
                    with manager.lock:
                        epoch = getattr(manager, '_evidence_cache_epoch', 0)
                        if epoch != protection_epoch:
                            protected = _protected(manager)
                            protection_epoch = epoch
                        directory = manager.directory(row['owner'], row['id'], restore=False)
                    def commit(publish):
                        with manager.lock:
                            current = manager.read(row['owner'], row['id'])
                            if (manager.stopping.is_set() or manager.busy() or current['state'] not in TERMINAL
                                    or epoch != getattr(manager, '_evidence_cache_epoch', 0) or policy() != configuration):
                                return None
                            return publish()
                    saved = None if row['id'] in protected else pack(directory, commit, manager.stopping.is_set)
                    if saved:
                        report['compressed_jobs'] += 1
                        for key, value in saved.items():
                            report[key] += value
                except (OSError, ValueError, zipfile.BadZipFile):
                    report['errors'] += 1
                    logging.exception('Discovery compression skipped %s; originals retained', row['id'])
                report['visited'] += 1
                if report['visited'] % 10 == 0:
                    atomic_json(root() / 'compression-status.json', {**report, 'updated_at': time.time()})
                if manager.stopping.wait(.01):
                    return
            report['state'] = 'complete' if policy() == configuration else 'paused'
            atomic_json(root() / 'compression-status.json', {**report, 'updated_at': time.time()})
            # Policy changes wake a new pass without a restart (including canary rollout).
            deadline = time.monotonic() + 1800
            while time.monotonic() < deadline and policy() == configuration and history_policy() == history_configuration:
                if manager.stopping.wait(5):
                    return

    def guarded_run():
        while not manager.stopping.is_set():
            try:
                run()
                return
            except Exception as exc:
                logging.exception('Discovery compression paused; original evidence retained')
                try:
                    atomic_json(root() / 'compression-status.json', {'state': 'retrying', 'error': str(exc)[:500], 'updated_at': time.time()})
                except OSError:
                    logging.warning('Could not save Discovery compression progress')
                if manager.stopping.wait(60):
                    return

    manager._compression_thread = Thread(target=guarded_run, name='discovery-compression', daemon=True)
    manager._compression_thread.start()
