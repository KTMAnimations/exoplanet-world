"""Retain exact historical reports without retaining superseded numerical inputs.

Only automatic, finished investigation attempts with a newer retained attempt
qualify. Current reports, reusable inputs, account notes and active dependencies
are protected. Activation is an explicit runtime policy, independent of releases.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import zipfile

from . import compression, ledger
from .archive import atomic_json, root

ACTIVE = {'queued', 'running', 'paused'}
TERMINAL = {'complete', 'failed', 'cancelled'}
GRACE = 86400
RECEIPT = 'history-storage.json'


def policy():
    try:
        value = json.loads((root() / 'detail-cache-policy.json').read_text())
        if 'history_jobs' in value and (not isinstance(value['history_jobs'], list)
                                        or not all(isinstance(job, str) for job in value['history_jobs'])):
            return {}
        return value if value.get('schema') == 1 and value.get('enabled') is True and value.get('history_enabled') is True else {}
    except (OSError, ValueError, AttributeError):
        return {}


def compacted(job):
    return job.get('history_storage', {}).get('state') == 'compacted'


def changed(manager):
    manager._evidence_cache_epoch = getattr(manager, '_evidence_cache_epoch', 0) + 1
    manager._evidence_cache_profile = None


def profile(manager):
    """Metadata-only dependency closure; never restore compressed evidence."""
    jobs = {row['id']: row['data'] for row in ledger.jobs()}
    protected = {key for key, job in jobs.items() if job['state'] in ACTIVE or job.get('evidence_pinned')}
    protected.update(getattr(manager, '_live_evidence_pins', set()))
    with ledger.connection() as db:
        protected.update(row[0] for row in db.execute("SELECT DISTINCT job FROM reviews WHERE disposition='follow-up'"))
    for path in (root() / 'surveys').glob('*/reviews/*.json'):
        try:
            if any(item.get('notes') or item.get('disposition') == 'follow-up'
                   for item in json.loads(path.read_text()).values()):
                protected.add(path.stem)
        except (OSError, ValueError, AttributeError):
            protected.add(path.stem)
    eligible = set()
    paths = [*(root() / 'shared' / 'investigations').glob('*.json'),
             *(root() / 'surveys').glob('*/investigations/*.json')]
    for path in paths:
        # Fail closed on unreadable records: no history pass can establish safety.
        record = json.loads(path.read_text())
        history = record.get('history', [])
        protected.update(key for key in (record.get('job_id'), record.get('source_job'), record.get('parent_job')) if key)
        if history:
            protected.add(history[-1]['job_id'])
            # The UI falls back to the last report if a later attempt failed.
            for attempt in reversed(history):
                job = jobs.get(attempt['job_id'])
                if (job and job['state'] == 'complete'
                        and compression.stored_exists(manager.directory(job['owner'], job['id'], restore=False), 'investigation.json')):
                    protected.add(job['id'])
                    break
            # Scheduling reuses the newest attempt for this exact input identity.
            reusable = next((h['job_id'] for h in reversed(history)
                             if h.get('source_hash') == record.get('source_hash')
                             and not compacted(jobs.get(h['job_id'], {}))), None)
            if reusable:
                protected.add(reusable)
            if record.get('shared') and record.get('automatic') and not record.get('user_requested'):
                eligible.update(h['job_id'] for h in history[:-1])
    queue = list(protected)
    while queue:
        job = jobs.get(queue.pop(), {})
        fields = ['parent_job', 'checks_job', 'recheck_basis', 'source_job', 'details_job']
        # Completed attempts need earlier reports for their dossier, not earlier
        # photons. Running attempts can still be copying their reuse inputs.
        if job.get('state') in ACTIVE:
            fields.append('reuse_job')
        for field in fields:
            key = job.get(field)
            if key and key not in protected:
                protected.add(key)
                queue.append(key)
    candidates = {key for key in eligible - protected if key in jobs
                  and jobs[key].get('shared') and jobs[key].get('survey')
                  and jobs[key].get('operation') == 'investigate' and jobs[key]['state'] in TERMINAL}
    return {'protected': protected, 'candidates': candidates, 'jobs': jobs}


def removable(name):
    """Keep JSON, reports, figures and source unchanged; discard large inputs only."""
    path = Path(name)
    return (not any(part.startswith('.') for part in path.parts)
            and (path.suffix.lower() in {'.fits', '.npz', '.npy', '.csv', '.bsp', '.pickle'}
                 or name.endswith('.fits.gz')))


def _identity(path):
    info = path.stat(follow_symlinks=False)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def compact(directory, commit, stopped=lambda: False):
    """Stage/verify outside manager.lock; publish under the existing storage lock.

    No bulk restoration is needed, even when free space is low. The durable
    receipt records hashes before removing any input. An interrupted pass resumes
    from it; report bytes and source identities never change.
    """
    directory = Path(directory)
    job = json.loads((directory / 'job.json').read_text())
    if (compacted(job) or not job.get('shared') or not job.get('survey')
            or job.get('operation') != 'investigate' or job['state'] not in TERMINAL):
        return None
    if not directory.resolve().is_relative_to((root() / 'shared' / 'jobs').resolve()):
        raise ValueError('Only automatic Discovery history can be compacted.')
    if (directory / '.remote-publication.json').exists() or compression._recent(directory):
        return None
    receipt_path = directory / RECEIPT
    receipt = (json.loads(compression.stored_bytes(directory, RECEIPT))
               if compression.stored_exists(directory, RECEIPT) else {'schema': 1, 'removed': {}})
    removed = dict(receipt['removed'])
    loose = {}
    for path in directory.rglob('*'):
        name = path.relative_to(directory).as_posix()
        if path.is_symlink() or any(parent.is_symlink() for parent in path.parents if parent != directory and parent.is_relative_to(directory)):
            raise ValueError('Linked history paths cannot be compacted.')
        if not path.is_file() or not removable(name):
            continue
        original = _identity(path)
        with path.open('rb') as stream:
            digest = compression._hash(stream)
        if stopped() or _identity(path) != original:
            return None
        loose[name] = original
        removed[name] = {'sha256': digest, 'bytes': original[2]}
    archive = directory / compression.ARCHIVE
    archive_identity = _identity(archive) if archive.exists() else None
    replacement = None
    try:
        if archive_identity:
            with compression._bundle(archive) as source:
                manifest = compression._manifest(source)
                # Older storage releases could bundle the journal. Recover it
                # above, then keep its mutable replacement outside the archive.
                discarded = {name for name in manifest if removable(name) or name == RECEIPT}
                if discarded:
                    fd, name = tempfile.mkstemp(prefix='.history-', dir=directory)
                    os.close(fd)
                    replacement = Path(name)
                    retained = {name: record for name, record in manifest.items() if name not in discarded}
                    with zipfile.ZipFile(replacement, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as target:
                        for name, record in manifest.items():
                            digest = hashlib.sha256()
                            with source.open(name) as incoming:
                                output = target.open(name, 'w') if name in retained else None
                                try:
                                    while chunk := incoming.read(65536):
                                        if stopped():
                                            return None
                                        digest.update(chunk)
                                        if output:
                                            output.write(chunk)
                                finally:
                                    if output:
                                        output.close()
                            if digest.hexdigest() != record['sha256']:
                                raise ValueError('History checksum mismatch; originals retained.')
                            if name in discarded and name != RECEIPT:
                                removed[name] = {'sha256': record['sha256'], 'bytes': record['bytes']}
                        target.writestr(compression.MANIFEST, json.dumps({'version': 1, 'files': retained}, separators=(',', ':')))
                    with replacement.open('rb') as stream:
                        os.fsync(stream.fileno())
                    with compression._bundle(replacement) as check:
                        for name, record in compression._manifest(check).items():
                            with check.open(name) as stream:
                                if compression._hash(stream) != record['sha256']:
                                    raise ValueError('Retained report verification failed.')

        def publish():
            with compression._lock(directory, blocking=False):
                if (stopped() or compression._recent(directory)
                        or (directory / '.remote-publication.json').exists()
                        or (_identity(archive) if archive.exists() else None) != archive_identity
                        or any(_identity(directory / name) != info for name, info in loose.items())):
                    return None
                current = json.loads((directory / 'job.json').read_text())
                if current['state'] not in TERMINAL or compacted(current):
                    return None
                before = sum((directory / name).stat().st_blocks * 512 for name in loose
                             if (directory / name).stat().st_nlink == 1)
                before += archive.stat().st_blocks * 512 if replacement is not None else 0
                atomic_json(receipt_path, {**receipt, 'state': 'compacting', 'removed': removed})
                compression._sync_directory(directory)
                if replacement is not None:
                    replacement.chmod(0o640)
                    replacement.replace(archive)
                    compression._sync_directory(directory)
                for name in loose:
                    (directory / name).unlink()
                after = archive.stat().st_blocks * 512 if replacement is not None else 0
                saved = max(0, before - after)
                atomic_json(receipt_path, {**receipt, 'state': 'compacted', 'removed': removed,
                                          'compacted_at': time.time(), 'saved_bytes': saved})
                current['history_storage'] = {'schema': 1, 'state': 'compacted', 'compacted_at': time.time()}
                atomic_json(directory / 'job.json', current)
                compression._sync_directory(directory)
                ledger.sync_files(directory)
                return {'saved_bytes': saved, 'removed_files': len(removed)}
        return commit(publish)
    finally:
        if replacement is not None:
            replacement.unlink(missing_ok=True)


def share_sources(directory, commit, stopped=lambda: False):
    """Deduplicate copied legacy wrappers once, retaining every path and byte."""
    from .evidence import SOURCE_FOLDERS, share_source_file
    directory = Path(directory)
    job = json.loads((directory / 'job.json').read_text())
    if job.get('source_storage_version') == 1 or job['state'] not in TERMINAL:
        return 0
    paths = [p for folder in SOURCE_FOLDERS for p in (directory / folder).rglob('*.py')
             if not any(part.startswith('.') for part in p.relative_to(directory).parts)]
    saved, tracked = 0, []
    for offset in range(0, len(paths), 32):
        if stopped():
            ledger.track_files(tracked)
            return saved
        batch = []
        for path in paths[offset:offset+32]:
            if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != directory and p.is_relative_to(directory)):
                raise ValueError('Linked source directories cannot be deduplicated.')
            info = _identity(path)
            content = path.read_bytes()
            stored = root() / 'artifacts' / 'source-files' / f'{hashlib.sha256(content).hexdigest()}.py'
            allocated = path.stat().st_blocks * 512 if path.stat().st_nlink == 1 and stored.exists() else 0
            batch.append((path, info, content, stored, allocated))
        def publish():
            if stopped() or any(_identity(path) != info for path, info, *_ in batch):
                return None
            released = 0
            for path, info, content, stored, allocated in batch:
                share_source_file(content, path)
                tracked.extend((path, stored))
                if path.stat().st_nlink > 1:
                    released += allocated
            return released
        result = commit(publish)
        if result is None:
            ledger.track_files(tracked)
            return saved
        saved += result
    def finish():
        ledger.track_files(tracked)
        current = json.loads((directory / 'job.json').read_text())
        current['source_storage_version'] = 1
        atomic_json(directory / 'job.json', current)
        return saved
    return commit(finish) or 0


def maintain(manager, stopped=lambda: False):
    """One pass on the existing low-priority storage thread, outside API locks."""
    configuration = policy()
    if not configuration:
        return
    report = {'state': 'running', 'visited': 0, 'compacted_jobs': 0, 'saved_bytes': 0, 'errors': 0}
    with manager.lock:
        epoch = getattr(manager, '_evidence_cache_epoch', 0)
        snapshot = profile(manager)
    # The file index identifies the few thousand copied source trees. Do not
    # traverse or rewrite tens of thousands of already compact screening records.
    prefix = str(root() / 'shared' / 'jobs') + '/'
    with ledger.connection() as db:
        source_jobs = {row[0][len(prefix):].split('/', 1)[0] for row in db.execute(
            "SELECT path FROM files WHERE path>=? AND path<? AND path LIKE '%.py'", (prefix, prefix+'\uffff'))}
    jobs = sorted((job for job in snapshot['jobs'].values() if job['state'] in TERMINAL and job.get('shared')
                   and ((job['id'] in snapshot['candidates'] and not compacted(job))
                        or (job['id'] in source_jobs and job.get('source_storage_version') != 1))),
                  key=lambda job: (job['id'] not in snapshot['candidates'], job.get('created_at', 0)))
    if configuration.get('history_jobs') is not None:
        jobs = [job for job in jobs if job['id'] in configuration['history_jobs']]
    report['total_jobs'] = len(jobs)
    atomic_json(root() / 'history-storage-status.json', {**report, 'updated_at': time.time()})
    for saved in jobs:
        if stopped() or policy() != configuration:
            break
        if manager.busy():
            break
        try:
            with manager.lock:
                current_epoch = getattr(manager, '_evidence_cache_epoch', 0)
                if epoch != current_epoch:
                    epoch, snapshot = current_epoch, profile(manager)
                job = manager.read(saved['owner'], saved['id'])
                directory = manager.directory(job['owner'], job['id'], restore=False)
            def commit(publish):
                with manager.lock:
                    current = manager.read(job['owner'], job['id'])
                    if (stopped() or manager.busy() or current['state'] not in TERMINAL
                            or getattr(manager, '_evidence_cache_epoch', 0) != epoch or policy() != configuration):
                        return None
                    return publish()
            # Sharing bytes does not remove scientific data, including for pinned
            # jobs. Numerical input expiry additionally requires the dependency audit.
            report['saved_bytes'] += share_sources(directory, commit, stopped)
            if (job['id'] in snapshot['candidates'] and not compacted(job)
                    and time.time() - job.get('completed_at', job.get('created_at', time.time())) >= GRACE):
                result = compact(directory, commit, stopped)
                if result:
                    report['compacted_jobs'] += 1
                    report['saved_bytes'] += result['saved_bytes']
                    # Its existing 30-second expiry batches protection changes.
                    # Clearing it after every job rebuilt the full index each time.
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            import logging
            report['errors'] += 1
            logging.exception('Historical Discovery inputs retained after storage error: %s', saved['id'])
        report['visited'] += 1
        if report['visited'] % 10 == 0:
            atomic_json(root() / 'history-storage-status.json', {**report, 'updated_at': time.time()})
    report['state'] = 'complete' if report['visited'] == len(jobs) else 'paused'
    atomic_json(root() / 'history-storage-status.json', {**report, 'updated_at': time.time()})
