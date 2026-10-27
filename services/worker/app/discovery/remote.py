"""Server-owned assignments for authenticated, explicitly enabled local computers.

Queue and publication mutations run under DiscoveryManager.lock; parallel upload
validation releases it between lease checks. Job JSON retains the lease across
supervisor restarts; the SQLite lease is only an index of that assignment.
"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
import shutil
import tempfile
from threading import BoundedSemaphore
import time
from uuid import UUID, uuid4

from . import ledger, limits, remote_bundle, survey
from .archive import atomic_json, root
from .limits import CapacityError, check_capacity, JOB_BYTES

LEASE_SECONDS = 180
POLL_SECONDS = 10
# Native helpers retain complete evidence locally until the server accepts it.
# Reserve bounded compute headroom now; publication still requires JOB_BYTES.
COMPUTE_RESERVATION_BYTES = 64 * 1024**2
VALIDATION_SLOTS = BoundedSemaphore(2)


def device_path(owner, device):
    return root() / 'computers' / str(UUID(str(owner))) / f'{UUID(str(device))}.json'


def read_device(owner, device):
    path = device_path(owner, device)
    return json.loads(path.read_text()) if path.exists() else {'id': str(device), 'enabled': False, 'last_seen_at': 0}


def active_jobs():
    return [row['data'] for row in ledger.jobs(shared=True, state={'running', 'paused'})
            if row['data'].get('remote_execution')]


def worker_id(device, slot=0):
    # Keep the original slot-zero identity for leases written by older helpers.
    return 'remote:' + str(device) + (':' + str(slot) if slot else '')


def status(owner):
    jobs = {}
    for job in active_jobs():
        if job['remote_execution']['owner'] == str(owner):
            jobs.setdefault(job['remote_execution']['device'], []).append(job)
    computers = []
    for path in device_path(owner, UUID(int=0)).parent.glob('*.json'):
        data = json.loads(path.read_text())
        assigned = sorted(jobs.get(data['id'], []), key=lambda job: (job['remote_execution'].get('slot', 0), job['id']))
        summaries = [{'id': job['id'], 'targets': job['targets'], 'progress': job.get('progress', 0),
                      'message': job.get('message', ''), 'slot': job['remote_execution'].get('slot', 0)} for job in assigned]
        online = data.get('last_seen_at', 0) > time.time() - 45
        computers.append({**data, 'online': online,
            'state': 'offline' if not online else 'update_required' if data.get('update_required') else
                     'pausing' if assigned and not data['enabled'] else 'paused' if not data['enabled'] or not survey.enabled() else
                     'waiting_for_observations' if data.get('busy') else 'running' if assigned else 'idle',
            'job': summaries[0] if summaries else None, 'jobs': summaries,
            'worker_count': max(1, min(32, data.get('slots', 1)))})
    return computers


def control(owner, device, enabled):
    data = read_device(owner, device)
    data['enabled'] = bool(enabled)
    atomic_json(device_path(owner, device), data)
    return data


def recover_publication(manager, job):
    # A publication journal remains loose; do not inflate old evidence at startup.
    directory = manager.directory(job['owner'], job['id'], restore=False)
    journal = directory / '.remote-publication.json'
    if not journal.exists(): return job
    saved = json.loads(journal.read_text())
    staging = directory / '.remote-evidence'
    remote_bundle.publish_files(staging, directory)
    job = saved['job']
    atomic_json(directory / 'job.json', job)
    ledger.release(job['id'])
    journal.unlink()
    shutil.rmtree(staging)
    # Startup reconciliation may have indexed the temporary publication files.
    # Remove those stale rows only after cleanup, scanning this job alone.
    ledger.sync_files(directory)
    return job


def maintain(manager):
    """Recover publication and requeue expired assignments without accepting late writes."""
    for job in active_jobs():
        job = recover_publication(manager, job)
        if job['state'] not in {'running', 'paused'}: continue
        remote = job['remote_execution']
        if remote['expires_at'] <= time.time():
            job.pop('remote_execution')
            job.update(state='queued', progress=0, message='Computer disconnected; waiting for another worker', pause_reason=None)
            directory = manager.directory(job['owner'], job['id'])
            (directory / 'progress.json').unlink(missing_ok=True)
            atomic_json(directory / 'job.json', job)
            ledger.release(job['id'])


def restore(manager, job):
    """Called before ordinary startup recovery resets running server jobs."""
    was_remote = bool(job.get('remote_execution'))
    job = recover_publication(manager, job)
    if not job.get('remote_execution'): return was_remote
    if job['state'] not in {'running', 'paused'}: return True
    remote = job['remote_execution']
    if remote['expires_at'] <= time.time(): return False
    worker, reservation = worker_id(remote['device'], remote.get('slot', 0)), JOB_BYTES
    if type(remote.get('reservation_bytes')) is int and remote['reservation_bytes'] == COMPUTE_RESERVATION_BYTES:
        reservation = COMPUTE_RESERVATION_BYTES
    if remote.get('kind') == 'browser':
        from .contribution import RESERVATION_BYTES
        worker = 'browser:' + remote['owner']
        reservation = RESERVATION_BYTES
        if remote.get('phase') == 'ready':
            reservation = max(0, reservation - job.get('browser_inputs', {}).get('bytes', 0))
    with ledger.connection() as db:
        db.execute('INSERT OR REPLACE INTO leases VALUES(?,?,?)',
                   (job['id'], worker, remote['expires_at']))
        db.execute('INSERT OR REPLACE INTO reservations VALUES(?,?,?)', (job['id'], reservation, time.time()))
    return True


def capacity():
    """Only recently polling enabled computers enlarge the bounded ready backlog."""
    from .contribution import capacity as browser_capacity
    return min(64, browser_capacity() + sum(max(1, min(32, data.get('slots', 1))) for path in (root() / 'computers').glob('*/*.json')
                      if (data := json.loads(path.read_text())).get('enabled')
                      and data.get('last_seen_at', 0) > time.time() - 45
                      and not data.get('update_required') and not data.get('busy')))


def assignment(job):
    remote = job['remote_execution']
    return {'attempt': remote['attempt'], 'expires_at': remote['expires_at'], 'protocol': remote['protocol'],
            'job': {k: v for k, v in job.items() if k not in {'remote_execution', 'saved', 'worker_id'}}}


def poll(manager, owner, device, payload):
    maintain(manager)
    now = time.time()
    data = read_device(owner, device)
    compatible = remote_bundle.compatible_protocol(payload.protocol, payload.platform)
    data.update(last_seen_at=now, name=payload.name, busy=payload.busy, slots=payload.slots,
                update_required=not compatible, error=payload.error)
    atomic_json(device_path(owner, device), data)
    current = next((j for j in active_jobs() if j['remote_execution']['device'] == str(device)
                    and j['remote_execution']['owner'] == str(owner)
                    and j['remote_execution'].get('slot', 0) == payload.slot), None)
    if current:
        remote = current['remote_execution']
        # An old helper may finish its assigned release after the server updates.
        compatible = payload.protocol == remote['protocol']
        if not compatible:
            return {'poll_seconds': POLL_SECONDS, 'enabled': data['enabled'], 'assignment': None,
                    'run': False, 'message': 'Update the local helper before running discovery.'}
        remote['expires_at'] = now + LEASE_SECONDS
        if payload.job == current['id'] and payload.attempt == remote['attempt']:
            if payload.abandon:
                current.pop('remote_execution')
                current.update(state='queued', progress=0, pause_reason=None, capacity_retry_at=now+60,
                               message='Local search interrupted; waiting to retry')
                atomic_json(manager.directory(current['owner'], current['id']) / 'job.json', current)
                ledger.release(current['id'])
                return {'poll_seconds': POLL_SECONDS, 'enabled': data['enabled'], 'assignment': None, 'run': False}
            current.update(progress=payload.progress, message=payload.message or 'Searching on a local computer')
        running = survey.enabled() and not payload.busy
        current.update(state='running' if running else 'paused', pause_reason=None if running else 'observations' if payload.busy else 'inactive')
        atomic_json(manager.directory(current['owner'], current['id']) / 'job.json', current)
        ledger.heartbeat(current['id'], worker_id(device, payload.slot))
        return {'poll_seconds': POLL_SECONDS, 'enabled': data['enabled'], 'run': running, 'assignment': assignment(current)}
    response = {'poll_seconds': POLL_SECONDS, 'enabled': data['enabled'], 'run': False, 'assignment': None,
                'message': 'Update the local helper. Discovery currently supports macOS and Linux.' if not compatible else
                           'Shared survey paused' if not survey.enabled() else 'Waiting for a search' if data['enabled'] else 'Enable this computer on the Discover page'}
    if not compatible or not data['enabled'] or not survey.enabled() or payload.busy or payload.job or manager.stopping.is_set():
        return response
    row = ledger.claim(worker_id(device, payload.slot), remote=True)
    if row is None:
        # Refill runs every second. An enabled idle slot should not lose ten
        # seconds just because its next claim briefly overtook that refill.
        return {**response, 'poll_seconds': 2}
    job = row['data']
    try:
        check_capacity(COMPUTE_RESERVATION_BYTES, job_id=job['id'])
        from .evidence import snapshot_source
        snapshot_source(manager.directory(job['owner'], job['id']), {})
        # Leave room to upgrade one finished helper to its full publication
        # allowance. Otherwise a quota full of small compute reservations could
        # prevent every completed helper from uploading and releasing its slot.
        ledger.reserve(job['id'], COMPUTE_RESERVATION_BYTES, limits.EVIDENCE_BYTES - JOB_BYTES)
        job.update(state='running', message='Starting on a local computer', progress=0, attempts=job.get('attempts', 0)+1,
                   remote_execution={'owner': str(owner), 'device': str(device), 'name': payload.name, 'slot': payload.slot,
                                     'reservation_bytes': COMPUTE_RESERVATION_BYTES,
                                     'attempt': str(uuid4()), 'expires_at': now+LEASE_SECONDS, 'protocol': payload.protocol})
        atomic_json(Path(row['path']), job)
        return {**response, 'run': True, 'assignment': assignment(job)}
    except CapacityError as exc:
        ledger.release(job['id'])
        data['error'] = str(exc)
        atomic_json(device_path(owner, device), data)
        return {**response, 'message': str(exc), 'error': str(exc)}
    except BaseException:
        ledger.release(job['id'])
        raise


def upload_job(manager, owner, device, job_id, attempt, checksum):
    """Fence both initial validation and final publication under the manager lock."""
    from fastapi import HTTPException
    job = manager.read(ledger.SHARED_OWNER, job_id)
    job = recover_publication(manager, job)
    receipt = job.get('remote_receipt', {})
    if receipt:
        if receipt != {'owner': str(owner), 'device': str(device), 'attempt': str(attempt), 'sha256': checksum}:
            raise HTTPException(409, 'A different result was already accepted.')
        return job
    remote = job.get('remote_execution', {})
    if remote.get('owner') != str(owner) or remote.get('device') != str(device) or remote.get('attempt') != str(attempt):
        raise HTTPException(409, 'This search assignment was superseded.')
    if job['state'] not in {'running', 'paused'} or remote['expires_at'] <= time.time():
        raise HTTPException(409, 'This search assignment expired or was cancelled.')
    return job


def validation_identity(job):
    """Fields read by bundle validation, excluding mutable heartbeat progress."""
    return {key: job.get(key) for key in ('id', 'request_key', 'targets', 'period_min', 'period_max',
            'trend_days', 'mask_known', 'source', 'sectors', 'archive_metadata')} | {
        'protocol': job.get('remote_execution', {}).get('protocol')}


def accept_parallel(manager, owner, device, job_id, attempt, archive, checksum):
    """Validate bounded independent uploads without stopping claims/heartbeats.

    Unique staging directories keep duplicate uploads isolated. Recheck the lease,
    receipt and scientific inputs before moving evidence into journaled publication.
    """
    with VALIDATION_SLOTS:
        with manager.lock:
            job = upload_job(manager, owner, device, job_id, attempt, checksum)
            if job.get('remote_receipt'):
                return {'accepted': True}
            check_capacity(JOB_BYTES, job_id=job['id'])
            snapshot = deepcopy(job)
        incoming = root() / 'incoming'
        incoming.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=incoming, prefix='validated-') as folder:
            outcome = remote_bundle.validate(archive, folder, snapshot, str(attempt))
            with manager.lock:
                return accept(manager, owner, device, job_id, attempt, archive, checksum,
                              prepared=(snapshot, Path(folder), outcome))


def accept(manager, owner, device, job_id, attempt, archive, checksum, *, prepared=None):
    from fastapi import HTTPException
    job = upload_job(manager, owner, device, job_id, attempt, checksum)
    if job.get('remote_receipt'):
        return {'accepted': True}
    remote = job['remote_execution']
    if prepared is not None and validation_identity(job) != validation_identity(prepared[0]):
        raise HTTPException(409, 'This search changed during evidence validation.')
    directory = manager.directory(job['owner'], job['id'])
    staging = directory / '.remote-evidence'
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    try:
        check_capacity(JOB_BYTES, job_id=job['id'])
        if prepared is None:
            outcome = remote_bundle.validate(archive, staging, job, str(attempt))
        else:
            staging.rmdir()
            prepared[1].rename(staging)
            outcome = prepared[2]
        job.update(state=outcome['state'], message='Local search complete' if outcome['state'] == 'complete' else 'Local search failed',
                   progress=100, pause_reason=None, completed_at=time.time(), errors=outcome.get('errors', {}),
                   execution={'kind': 'local', 'protocol': remote['protocol']},
                   remote_receipt={'owner': str(owner), 'device': str(device), 'attempt': str(attempt), 'sha256': checksum})
        job.pop('remote_execution')
        # Journal first: interrupted publication is replayed before expiry/reassignment.
        atomic_json(directory / '.remote-publication.json', {'job': job})
        recover_publication(manager, job)
    finally:
        if not (directory / '.remote-publication.json').exists(): shutil.rmtree(staging, ignore_errors=True)
    try:
        manager.completed_stages(job)
    except (ValueError, OSError):
        import logging
        logging.exception('Local discovery follow-up will retry during reconciliation')
    return {'accepted': True}
