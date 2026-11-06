"""Permanent screening records with bounded, locally rebuildable detail data."""
from __future__ import annotations

import hashlib
from collections import deque
import json
from pathlib import Path
import time

from . import ledger
from .archive import atomic_json, root
from .limits import CapacityError, EVIDENCE_BYTES
from .compression import ARCHIVE

ACTIVE = {'queued', 'running', 'paused'}
TERMINAL = {'complete', 'failed', 'cancelled'}
# Follow-up stages reopen a search's details days later; expiring them sooner only
# downloads the same light curves again. A quarter of the evidence budget, at least 2 GiB.
TTL = 7 * 86400
VIEW_GRACE = 900
CACHE_BYTES = max(2 * 1024**3, EVIDENCE_BYTES // 4)
VISUALS = {'curve', 'periodogram', 'folded', 'figures'}


class DetailsPending(CapacityError):
    pass


def expired(job):
    return job.get('evidence_cache', {}).get('state') in {'expiring', 'expired'}


def compact_result(value):
    """Keep every saved scalar measurement, decision and provenance value."""
    if isinstance(value, dict):
        return {key: compact_result(item) for key, item in value.items()
                if not (key in VISUALS and isinstance(item, list))}
    if isinstance(value, list):
        return [compact_result(item) for item in value]
    return value


def eligible(job):
    return (job.get('shared') and job.get('survey') and job.get('state') in TERMINAL
            and job.get('operation') != 'investigate' and not job.get('investigation_id'))


def cached_file(path):
    return (path.suffix.lower() in {'.npz', '.npy', '.fits', '.csv', '.png', '.bsp'}
            or path.name.endswith('.fits.gz')
            or path.name == ARCHIVE or (path.name.startswith('pixels-') and path.suffix == '.json'))


def status(manager, job, viewer=None):
    from .history_storage import compacted
    if compacted(job):
        return {'state': 'ready', 'summary_only': True, 'message': 'Earlier attempt; reports retained.'}
    if not expired(job):
        return {'state': 'ready'}
    child_id = job.get('details_job')
    if job.get('cache_rebuild_of'):
        original = manager.read(job['owner'], job['cache_rebuild_of'])
        child_id = original.get('details_job', child_id)
    if child_id:
        try:
            child = manager.read(job['owner'], child_id)
            if child['state'] == 'complete' and not expired(child):
                return {'state': 'rebuilt', 'job_id': child_id, 'message': 'Regenerated details ready'}
            if child['state'] in ACTIVE:
                message = child.get('message', 'Details queued')
                if child['state'] == 'queued':
                    from .remote import capacity, status as computers
                    from .survey import shared_state
                    # Without a computer to take it, the server runs it after the local grace period.
                    message = ('Checking locally computed details' if child.get('browser_proposal') or child.get('browser_submitted_count')
                               else 'Details queued')
                    if shared_state().get('enabled') is False:
                        message = 'Discovery is paused.'
                    elif not capacity() and viewer and any(
                            device.get('enabled') and device.get('online') and device.get('update_required')
                            for device in computers(viewer)):
                        message = 'Update the local helper to prepare details.'
                return {'state': child['state'], 'job_id': child_id, 'message': message,
                        'progress': child.get('progress', 0)}
            if child['state'] in {'failed', 'cancelled'}:
                return {'state': 'failed', 'job_id': child_id,
                        'message': 'Details could not be rebuilt.'}
        except FileNotFoundError:
            pass
    return {'state': 'expired', 'message': 'Detailed data is no longer cached.'}


def touch(manager, job):
    job['evidence_cache'] = {**job.get('evidence_cache', {}), 'accessed_at': time.time()}
    atomic_json(manager.directory(job['owner'], job['id']) / 'job.json', job)


def temporary_failure(manager, original, child_id):
    """A rebuild stopped by an archive outage or rate limit ("Retry shortly"); opening the
    page again retries it without asking."""
    try:
        child = manager.read(original['owner'], child_id)
    except FileNotFoundError:
        return False
    errors = child.get('errors') or {}
    text = ' '.join([str(child.get('message') or ''), *map(str, errors.values() if isinstance(errors, dict) else errors)])
    return 'retry shortly' in text.lower()


def request(manager, owner, job_id, retry=False, *, investigation=False):
    """An explicit detail open is idempotent across tabs and accounts."""
    job = manager.read(owner, job_id)
    if not expired(job):
        if job['state'] in TERMINAL:
            touch(manager, job)
        return job
    original = manager.read(owner, job.get('cache_rebuild_of', job_id))
    current = status(manager, original)
    if current['state'] == 'rebuilt':
        touch(manager, manager.read(owner, current['job_id']))
        return original
    if current['state'] in ACTIVE or (current['state'] == 'failed' and not retry and not temporary_failure(manager, original, current['job_id'])):
        if investigation and current['state'] in ACTIVE:
            child = manager.read(owner, current['job_id'])
            if not child.get('investigation_dependency'):
                atomic_json(manager.directory(child['owner'], child['id']) / 'job.json',
                            {**child, 'investigation_dependency': True})
        return original
    pending = [row for row in ledger.jobs(state=ACTIVE) if row['data'].get('cache_rebuild_of')]
    if len(pending) >= 8:
        raise DetailsPending('The details queue is full. Try again shortly.')
    folder = manager.directory(owner, original['id'])
    results = [json.loads(path.read_text()) for path in folder.glob('result-*.json')]
    products = [product for result in results for product in result.get('selected_products', [])]
    options = {key: original[key] for key in
               ('targets', 'sectors', 'source', 'period_min', 'period_max', 'trend_days', 'mask_known')}
    if original.get('extended_search'):
        options['extended_search'] = True
    if products or original.get('products'):
        options['products'] = products or original['products']
    child = manager.create(original['owner'], {**options, 'operation': 'search', 'shared': True,
        'survey': True, 'parent_job': original['id'], 'cache_rebuild_of': original['id'],
        'local_only': True, 'evidence_pinned': bool(original.get('evidence_pinned')),
        'investigation_dependency': investigation,
        'original_result_hashes': original.get('evidence_cache', {}).get('result_hashes', {})})
    original['details_job'] = child['id']
    atomic_json(folder / 'job.json', original)
    if job['id'] != original['id']:
        job['details_job'] = child['id']
        atomic_json(manager.directory(owner, job['id']) / 'job.json', job)
    return original


def require_parent(manager, owner, request_data):
    """Future stages can use regenerated data while retaining the original version."""
    if request_data.get('cache_rebuild_of'):
        return request_data
    if request_data.get('operation') == 'recheck' and request_data.get('covariance_only'):
        from .covariance.policy import VERSION
        if request_data.get('covariance_policy_version') == VERSION:
            # This stage restores one hash-pinned reference FITS when necessary.
            # Rebuilding all supplemental searches would duplicate work and
            # cannot add information to the frozen one-sector experiment.
            return request_data
    updated = dict(request_data)
    pending = False
    basis = (request_data.get('source_job') if request_data.get('operation') == 'investigate' else
             request_data.get('recheck_basis') if request_data.get('operation') == 'recheck' else
             request_data.get('checks_job') if request_data.get('operation') == 'followup' else None)
    for field in ('parent_job', 'checks_job', 'recheck_basis', 'source_job'):
        if field == 'parent_job' and basis and request_data.get(field) != basis:
            continue  # Lineage metadata; the actual scientific basis is checked below.
        parent_id = request_data.get(field)
        if not parent_id:
            continue
        try:
            parent = manager.read(owner, parent_id)
        except FileNotFoundError:
            # Missing legacy references follow the stage's existing validation;
            # they are not evidence evicted by this cache policy.
            continue
        if not expired(parent):
            continue
        request(manager, owner, parent_id, investigation=request_data.get('operation') == 'investigate')
        current = status(manager, manager.read(owner, parent_id))
        if current['state'] != 'rebuilt':
            pending = True
        else:
            updated[field] = current['job_id']
            updated.setdefault('original_references', {})[field] = parent_id
    if pending:
        raise DetailsPending('Waiting for locally rebuilt details.')
    return updated


def pin(manager, job, keep=True):
    # The durable pin is the existing account-private review, never a mutation
    # of shared evidence that could reveal another observer's choices.
    live = getattr(manager, '_live_evidence_pins', set())
    for job_id in (job['id'], job.get('details_job')):
        if job_id:
            live.add(job_id) if keep else live.discard(job_id)
    manager._live_evidence_pins = live
    manager._legacy_evidence_pins = None
    manager._evidence_cache_profile = None
    manager._evidence_cache_epoch = getattr(manager, '_evidence_cache_epoch', 0)+1


def _profile(manager, now):
    with ledger.connection() as db:
        cached_rows = db.execute("SELECT payload FROM jobs WHERE shared=1 AND "
            "COALESCE(json_extract(payload,'$.evidence_cache.state'),'ready') IN ('ready','expiring') "
            "AND state IN ('complete','failed','cancelled')").fetchall()
    jobs = {job['id']:job for row in cached_rows if (job := json.loads(row['payload']))}
    for row in ledger.jobs(state=ACTIVE) + ledger.jobs(operation='investigate'):
        jobs[row['id']] = row['data']
    from .history_storage import compacted
    protected = {key for key, job in jobs.items() if job['state'] in ACTIVE
                 or job.get('evidence_pinned') or ((job.get('operation') == 'investigate'
                 or job.get('investigation_id')) and not compacted(job))}
    with ledger.connection() as db:
        protected.update(row[0] for row in db.execute("SELECT DISTINCT job FROM reviews WHERE disposition='follow-up'"))
    # A search a queued investigation is waiting on keeps its details until that investigation
    # runs; expiring them first only queues a rebuild of the same data.
    for path in [*(root() / 'shared' / 'investigations').glob('*.json'), *(root() / 'surveys').glob('*/investigations/*.json')]:
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if record.get('state') in ACTIVE:
            protected.update(job_id for job_id in (record.get('source_job'), record.get('parent_job')) if job_id)
    # Older account notes predate the explicit pin marker. They are small human
    # records, not a traversal of the scientific arrays or FITS directories.
    legacy = getattr(manager, '_legacy_evidence_pins', None)
    if legacy is None:
        legacy = set()
        for path in (root() / 'surveys').glob('*/reviews/*.json'):
            try:
                if any(item.get('notes') or item.get('disposition') == 'follow-up'
                       for item in json.loads(path.read_text()).values()):
                    legacy.add(path.stem)
            except (OSError, ValueError, AttributeError):
                legacy.add(path.stem)
        manager._legacy_evidence_pins = legacy
    protected.update(legacy)
    queue = list(protected)
    while queue:
        key = queue.pop()
        job = jobs.get(key)
        if job is None:
            with ledger.connection() as db:
                row = db.execute('SELECT payload FROM jobs WHERE id=?', (key,)).fetchone()
            job = json.loads(row['payload']) if row else {}
        for field in ('parent_job', 'checks_job', 'recheck_basis', 'source_job'):
            parent = job.get(field)
            if parent and parent not in protected:
                protected.add(parent)
                queue.append(parent)
        child = job.get('details_job')
        if child and child not in protected:
            protected.add(child)
            queue.append(child)
    cached = {key: job for key, job in jobs.items() if eligible(job) and not expired(job)}
    blocks = {}
    per_job = {}
    with ledger.connection() as db:
        for job_id, job in cached.items():
            prefix = str(manager.directory(job['owner'], job_id, restore=False)) + '/'
            for row in db.execute('SELECT path,device,inode,size FROM files WHERE path>=? AND path<?', (prefix, prefix+'\uffff')):
                if not (cached_file(Path(row['path'])) or Path(row['path']).name.startswith('result-')):
                    continue
                identity = (row['device'], row['inode'])
                blocks[identity] = row['size']
                per_job.setdefault(job_id, {})[identity] = row['size']
    candidates = [job for job in jobs.values() if eligible(job) and
                  job.get('evidence_cache', {}).get('state') != 'expired' and job['id'] not in protected]
    # Searches whose signals were all screened out expire first: nothing reopens them.
    with ledger.connection() as db:
        followed = {row[0] for row in db.execute('SELECT job FROM entries WHERE shared=1 AND monitoring=1')}
    candidates.sort(key=lambda job: ((job.get('cache_rebuild_of') or job.get('parent_job') or job['id']) in followed,
                                     job.get('evidence_cache', {}).get('accessed_at', job.get('completed_at', job.get('created_at', 0)))))
    return {'until': now+30, 'candidates': deque(candidates), 'protected': protected,
            'bytes': sum(blocks.values()), 'sizes': {key:sum(value.values()) for key,value in per_job.items()}}


def compact(manager, job):
    """Crash-resumable expiry. Permanent measurements and classifications survive."""
    if not eligible(job) or job.get('evidence_pinned') or job['id'] in getattr(manager, '_live_evidence_pins', set()):
        return False
    directory = manager.directory(job['owner'], job['id'])
    if not directory.resolve().is_relative_to((root() / 'shared' / 'jobs').resolve()):
        raise ValueError('Only automatic Discovery evidence can expire.')
    if (directory / '.remote-publication.json').exists():
        return False
    from .history_storage import compacted
    if any(row['state'] in ACTIVE or (row['data'].get('operation') == 'investigate' and not compacted(row['data']))
           for row in ledger.descendant_jobs(job['id'])):
        return False
    reports = [path for path in directory.glob('result-*.json') if not path.is_symlink()]
    previous = job.get('evidence_cache', {})
    hashes = dict(previous.get('result_hashes', {}))
    payloads = []
    for path in reports:
        original = path.read_bytes()
        hashes.setdefault(path.name, hashlib.sha256(original).hexdigest())
        payload = compact_result(json.loads(original))
        if 'screening_summary' not in payload:
            from .survey import summarize
            payload['screening_summary'] = summarize({'results': [payload]})
        payloads.append((path, payload))
    job['evidence_cache'] = {**previous, 'state': 'expiring', 'result_hashes': hashes}
    atomic_json(directory / 'job.json', job)
    for path, payload in payloads:
        atomic_json(path, payload)
    for path in directory.rglob('*'):
        if (path.is_file() and not path.is_symlink() and cached_file(path)
                and not any(part.startswith('.') for part in path.relative_to(directory).parts)):
            path.unlink()
    ledger.sync_files(directory)
    job['evidence_cache'].update(state='expired', expired_at=time.time())
    atomic_json(directory / 'job.json', job)
    return True


def maintain(manager):
    """Bounded work on the existing maintenance thread, never on list requests."""
    # Enable once the matching API/frontend release has passed live checks.
    # Existing installations remain intact during the first deployment/rollback.
    try:
        policy = json.loads((root() / 'detail-cache-policy.json').read_text())
        if policy.get('schema') != 1 or policy.get('enabled') is not True:
            return 0
    except (OSError, ValueError, AttributeError):
        return 0
    now = time.time()
    profile = getattr(manager, '_evidence_cache_profile', None)
    if not profile or profile['until'] <= now:
        epoch = getattr(manager, '_evidence_cache_epoch', 0)
        profile = _profile(manager, now)
        with manager.lock:
            if epoch != getattr(manager, '_evidence_cache_epoch', 0):
                return 0
            manager._evidence_cache_profile = profile
    deadline = time.monotonic()+.2
    done = 0
    while profile['candidates'] and done < 32 and time.monotonic() < deadline:
        saved = profile['candidates'].popleft()
        with manager.lock:
            if getattr(manager, '_evidence_cache_profile', None) is not profile:
                return done
            job = manager.read(saved['owner'], saved['id'])
            if job['id'] in profile['protected'] or job.get('evidence_pinned'):
                continue
            cache = job.get('evidence_cache', {})
            accessed = cache.get('accessed_at', 0)
            age = now-max(accessed, job.get('completed_at', job.get('created_at', now)))
            if cache.get('state') != 'expiring' and (accessed > now-VIEW_GRACE or
                    (age < TTL and profile['bytes'] <= CACHE_BYTES)):
                continue
            if compact(manager, job):
                profile['bytes'] = max(0, profile['bytes']-profile['sizes'].get(job['id'], 0))
                done += 1
    return done
