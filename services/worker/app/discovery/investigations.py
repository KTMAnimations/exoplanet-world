"""Persistent candidate investigations; original searches and assessments stay intact."""
from __future__ import annotations

import hashlib
import json
import logging
import math
from pathlib import Path
import time
from uuid import NAMESPACE_URL, uuid5

from .archive import atomic_json, root, tic_id
from .catalog_policy import CLASS_VERSION, consensus

# Already categorized: no open question for an automatic investigation to answer.
CATEGORIZED = {'confirmed', 'rejected', 'binary'}
from .manager import ACTIVE, SHARED_OWNER, identifier
from .limits import CapacityError
from .investigation_science import INVESTIGATION_VERSION
from . import ledger


def folder(owner):
    return root() / ('shared' if str(owner) == SHARED_OWNER else f'surveys/{identifier(owner)}') / 'investigations'


def path_for(owner, investigation_id):
    name = identifier(investigation_id) + '.json'
    shared = folder(SHARED_OWNER) / name
    return shared if shared.exists() else folder(owner) / name


def read(owner, investigation_id):
    path = path_for(owner, investigation_id)
    if not path.is_file():
        raise FileNotFoundError('Investigation not found.')
    return json.loads(path.read_text())


def visible(owner):
    paths = list(folder(SHARED_OWNER).glob('*.json'))
    if str(owner) != SHARED_OWNER:
        paths += list(folder(owner).glob('*.json'))
    return [json.loads(p.read_text()) for p in paths]


def retired_automatic(record):
    """Second look no longer admits or retries automatic TCE investigations."""
    return bool(record.get('automatic') and record.get('source_type') == 'catalog'
                and record.get('catalog_candidate', {}).get('source') == 'TCE')


def removal_path(owner, investigation_id):
    return root() / 'surveys' / identifier(owner) / 'investigation-removals' / f'{identifier(investigation_id)}.json'


def set_removed(manager, owner, investigation_id, removed):
    with manager.lock:
        record = read(owner, investigation_id)
        marker = removal_path(owner, investigation_id)
        if removed:
            atomic_json(marker, {'removed_at': time.time()})
        else:
            marker.unlink(missing_ok=True)
        return public_record(manager, owner, record)


def withdraw(manager, owner, investigation_id):
    """Undo an Investigate click: drop this account's request, and the investigation itself if
    nothing else wants it and it has no report yet. A finished report stays for Delete or Remove."""
    owner, investigation_id = identifier(owner), identifier(investigation_id)
    try:
        record = read(owner, investigation_id)
    except FileNotFoundError:
        return {'withdrawn': False}
    if record.get('history') or record.get('deleting'):
        return {'withdrawn': False}
    if not record.get('shared'):
        try:
            delete_catalog(manager, owner, investigation_id)
        except ValueError:
            return {'withdrawn': False}  # Its evidence is referenced elsewhere; the decision still resets.
        return {'withdrawn': True}
    (root() / 'surveys' / owner / 'investigation-contributions' / f'{investigation_id}.json').unlink(missing_ok=True)
    with manager.lock:
        record = read(owner, investigation_id)
        others = any((path / f'{investigation_id}.json').exists() for path in (root() / 'surveys').glob('*/investigation-contributions'))
        if record.get('automatic') and record.get('user_requested') and not others:
            record['user_requested'] = False
            atomic_json(path_for(owner, investigation_id), record)
        if record.get('automatic') or others or record.get('history') or record.get('job_id'):
            return {'withdrawn': False}
        path_for(owner, investigation_id).unlink(missing_ok=True)
    return {'withdrawn': True}


def delete_catalog(manager, owner, investigation_id):
    """Delete one account's catalog workspace, never its original observations."""
    import shutil
    owner, investigation_id = identifier(owner), identifier(investigation_id)
    with manager.lock:
        record = read(owner, investigation_id)
        if record.get('shared') or record.get('source_type') != 'catalog':
            raise ValueError('Only private candidate investigations can be deleted. Use Remove for shared evidence.')
        # Include an attempt written just before a supervisor restart, even when
        # its ID had not yet been added to the investigation record.
        attempts = [row['data'] for row in ledger.jobs(owner=owner, shared=False, operation='investigate')
                    if row['data'].get('investigation_id') == investigation_id]
        attempt_ids = {job['id'] for job in attempts}
        # rmtree can remove job.json before encountering a locked file. Retain
        # cleanup identities outside those directories so an index rebuild cannot
        # hide a partly deleted report from the next Delete attempt.
        if record.get('deleting'):
            for job_id in record.get('deletion_jobs', []):
                job_id = identifier(job_id)
                if job_id not in attempt_ids:
                    attempts.append({'id': job_id, 'owner': owner, 'source_type': 'catalog'})
                    attempt_ids.add(job_id)
        other_records = [r for r in visible(owner) if r['id'] != investigation_id]
        for job in attempts:
            if manager.directory(owner, job['id'], restore=False) != root() / 'jobs' / owner / job['id']:
                raise ValueError('Shared evidence cannot be deleted.')
            if (job.get('source_type') != 'catalog' or job.get('owner') != owner
                    or ledger.jobs(parent=job['id'])
                    or any(job['id'] in {r.get('parent_job'), r.get('source_job'), r.get('job_id'),
                                        *(h['job_id'] for h in r.get('history', []))} for r in other_records)):
                raise ValueError('This evidence is referenced elsewhere and cannot be deleted.')
        for job in attempts:
            if (manager.directory(owner, job['id'], restore=False) / 'job.json').exists():
                # Completed attempts have nothing to stop. cancel() returns a
                # detailed status, which reads every report we are about to erase.
                # Read current metadata rather than trusting a stale ledger row.
                if manager.read(owner, job['id'])['state'] in ACTIVE:
                    manager.cancel(owner, job['id'])  # Join active numerical work before removing files.
        # Suppress retries before removing files. If filesystem cleanup fails,
        # repeating Delete can finish without starting another investigation.
        record.update(deleting=True, deletion_jobs=sorted(attempt_ids), state='needs_followup', job_id=None, history=[],
                      message='Deletion incomplete. Try Delete again.', progress=0)
        atomic_json(path_for(owner, investigation_id), record)
        for job in attempts:
            directory = manager.directory(owner, job['id'], restore=False)
            if directory.exists():
                shutil.rmtree(directory)
            ledger.forget_job(job['id'])
            manager.reviews(owner, job['id']).unlink(missing_ok=True)
        for directory in ('investigation-removals', 'investigation-contributions'):
            (root() / 'surveys' / owner / directory / f'{investigation_id}.json').unlink(missing_ok=True)
        path_for(owner, investigation_id).unlink()
        return {'deleted': True}


def public_record(manager, owner, record, detail=False):
    from .hunt import catalogued_binary
    record = dict(record)
    record['removed'] = removal_path(owner, record['id']).exists()
    record['binary_catalog'] = catalogued_binary(record['tic'], record.get('period_days'))
    job = current = None
    display_job = record.get('job_id')
    if display_job:
        # A list row needs only the job's state and progress: read its files
        # directly instead of waiting for the supervisor's lock in manager.status.
        job = _job_report(manager, owner, display_job) if detail else _job_state(manager, owner, display_job)
        current = job
        if record.get('job_id') and job['state'] in ACTIVE:
            record.update(state=job['state'], progress=job['progress'], message=job['message'], pause_reason=job.get('pause_reason'))
    if not detail and (not job or job['state'] in ACTIVE) and record.get('history'):
        display_job = record['history'][-1]['job_id']
    # Keep the last completed report visible while the next attempt is queued,
    # running or failed. Activity belongs to the current job; evidence does not.
    if detail and (not job or not job.get('investigation') or job['state'] in ACTIVE):
        for attempt in reversed(record.get('history', [])):
            try:
                previous = _job_report(manager, owner, attempt['job_id'])
            except FileNotFoundError:
                continue
            if previous.get('investigation'):
                job = previous
                display_job = attempt['job_id']
                break
    if display_job:
        record['evidence_job'] = display_job
    if record['state'] in ACTIVE:
        # A storage wait ends at its retry time; the label must not outlive it.
        storage = (record.get('pause_reason') == 'storage'
                   and (record.get('retry_at', 0) > time.time() or (current or {}).get('state') == 'paused'
                        or (current or {}).get('capacity_retry_at', 0) > time.time()))
        if storage:
            record['wait_reason'] = 'storage'
        elif record.get('pause_reason') == 'queue':
            # DetailsPending: its search's evidence is rebuilt first; admission clears this.
            record['wait_reason'] = 'details'
        elif record['state'] == 'queued' and not record.get('job_id') and record.get('retry_at', 0) > time.time():
            record['wait_reason'] = 'retry'
        elif manager.blocked_by_observations or record.get('pause_reason') == 'observations':
            record['wait_reason'] = 'observations'
        elif record['state'] == 'queued' and (
            (manager.current and manager.current[1] != record.get('job_id'))
            or any(row['id'] != record.get('job_id') for row in ledger.jobs(state={'running', 'paused'}))
            or any(row['id'] != record.get('job_id') for row in ledger.jobs(operation='investigate', state=ACTIVE))
        ):
            record['wait_reason'] = 'worker'
    if detail and job:
        # The viewer shows this signal's figures and the investigation report.
        # Source checks, other candidates and arrays stay in the export.
        record['job'] = {key: job[key] for key in ('id', 'investigation') if key in job}
        record['job']['results'] = [viewer_result(result, record['rank']) for result in job.get('results', []) if str(result.get('tic')) == str(record['tic'])]
    return record


def viewer_result(result, rank):
    """One result reduced to what the investigation page draws for one signal."""
    candidates = [{'rank': c['rank'], 'figures': c.get('figures', [])} for c in result.get('candidates', []) if c.get('rank') == rank]
    signals = [{'rank': s['rank'], 'figure': s.get('figure')} for s in ((result.get('followup') or {}).get('joint') or {}).get('signals', [])
               if s.get('rank') == rank]
    return {'tic': result.get('tic'), 'candidates': candidates, **({'followup': {'joint': {'signals': signals}}} if signals else {})}


def _job_state(manager, owner, job_id):
    """State, progress and message of a job from its files, as manager.status reports them."""
    job = manager.read(owner, job_id)
    if job['state'] == 'running':
        progress = manager.directory(owner, job_id, restore=False) / 'progress.json'
        try:
            job.update(json.loads(progress.read_text()))
        except (FileNotFoundError, ValueError):
            pass
    return job


def _job_report(manager, owner, job_id):
    """A job with its results and investigation report, read from compressed evidence
    in place: manager.status(detail=True) restored every evidence file to disk first."""
    from .compression import result_documents, stored_bytes, stored_exists
    job = _job_state(manager, owner, job_id)
    directory = manager.directory(owner, job_id, restore=False)
    job['results'] = [result for _, result in result_documents(directory)]
    if stored_exists(directory, 'investigation.json'):
        job['investigation'] = json.loads(stored_bytes(directory, 'investigation.json'))
    return job


GROUPS = {'ready': {'ready'}, 'followup': {'needs_followup'}, 'active': ACTIVE, 'known': {'reported'}}


def _science_state(manager, owner, record):
    """What the latest report found, for records finished before they cached it."""
    from .compression import stored_bytes, stored_exists
    if not record.get('history'):
        return None
    try:
        directory = manager.directory(SHARED_OWNER if record.get('shared') else owner, record['history'][-1]['job_id'], restore=False)
        return json.loads(stored_bytes(directory, 'investigation.json')).get('science_state') if stored_exists(directory, 'investigation.json') else None
    except (OSError, ValueError, KeyError):
        return None


def queue_positions():
    """The order queued investigations start in, as maintain() admits them if nothing new
    arrives: requested ones first, then by admission_key, every fourth automatic turn
    taking the oldest. Ones waiting on a retry time or a details rebuild have no place yet."""
    now = time.time()
    records = [json.loads(path.read_text()) for path in [*folder(SHARED_OWNER).glob('*.json'), *(root() / 'surveys').glob('*/investigations/*.json')]]
    ready = [r for r in records if r['state'] == 'queued' and not r.get('job_id') and not r.get('deleting') and not retired_automatic(r)
             and r.get('retry_at', 0) <= now and r.get('pause_reason') != 'queue']
    try:
        admitted = json.loads((root() / 'investigation-scheduler.json').read_text()).get('automatic_admissions', 0)
    except (OSError, ValueError):
        admitted = 0
    order = sorted((r for r in ready if is_requested(r)), key=admission_key)
    automatic = [r for r in ready if not is_requested(r)]
    lanes = (iter(sorted(automatic, key=admission_key)), iter(sorted(automatic, key=lambda r: admission_key(r, True))))
    taken = set()
    while len(order) < len(ready):
        admitted += 1
        record = next(r for r in lanes[admitted % 4 == 0] if r['id'] not in taken)
        taken.add(record['id'])
        order.append(record)
    return {record['id']: number for number, record in enumerate(order, 1)}
ORDER = {'ready': 0, 'needs_followup': 1, 'running': 2, 'paused': 3, 'queued': 4, 'reported': 5}


def requested(owner, record):
    """This account started it: a private investigation, or a shared one it asked for."""
    if not record.get('shared'):
        return True
    return (root() / 'surveys' / identifier(owner) / 'investigation-contributions' / f'{record["id"]}.json').exists()


def listing(manager, owner, page=1, group=None, scope=None, novel=False):
    """One page of investigations; ``scope`` 'mine' or 'automatic' splits this account's requests from the rest."""
    from .survey import enabled
    # Records are replaced atomically, so reading them needs no lock; holding the
    # supervisor's lock here made every list wait on the worker pool and maintenance.
    rows = [r for r in visible(owner) if not removal_path(owner, r['id']).exists()]
    catalog_pending = 0
    if novel:
        from .reported_signals import catalog_index, snapshot, unavailable
        index = catalog_index(snapshot())
        catalog_pending = sum(not index.checked(row['tic']) for row in rows)
        rows = [row for row in rows if row['state'] != 'reported'
                and row.get('catalog_class') not in {'confirmed', 'rejected', 'binary'}
                and not row.get('catalog_match')
                and (row.get('catalog_class') != 'unresolved' or ('catalog_match' in row and row['catalog_match'] is None))
                and index.checked(row['tic']) and not index.period_association(row['tic'], row.get('period_days'))]
    mine = {r['id'] for r in rows if requested(owner, r)}
    scopes = {'mine': len(mine), 'automatic': len(rows) - len(mine)}
    if scope:
        rows = [r for r in rows if (r['id'] in mine) == (scope == 'mine')]
    counts = {name: sum(1 for r in rows if r['state'] in states) for name, states in GROUPS.items()}
    total = len(rows)
    if group:
        rows = [r for r in rows if r['state'] in GROUPS[group]]
    # Results first, then work in progress; the queue in starting order, otherwise newest first.
    positions = queue_positions() if group in {None, 'active'} else {}
    # An admitted record stays 'queued' with its job's ID until the job finishes.
    rows.sort(key=lambda r: (ORDER.get('running' if r['state'] == 'queued' and r.get('job_id') else r['state'], 6),
                             positions.get(r['id'], math.inf), -r['updated_at']))
    start = (page - 1) * 20
    return {'items': [{**public_record(manager, owner, row), **({'queue_position': positions[row['id']]} if row['id'] in positions else {}),
                       **({'science_state': row.get('science_state') or _science_state(manager, owner, row)} if row['state'] in {'ready', 'needs_followup', 'reported'} else {})}
                      for row in rows[start:start + 20]],
            'page': page, 'has_more': start + 20 < len(rows), 'enabled': enabled(), 'counts': counts, 'total': total,
            'scopes': scopes, **({'catalog_pending': catalog_pending, 'catalog_unavailable': unavailable(index)} if novel else {})}


def source_result(manager, owner, job_id, tic):
    job = manager.read(owner, job_id)
    if job.get('operation') == 'investigate':
        raise ValueError('Choose a discovery search.')
    from .compression import result_bytes
    content = result_bytes(manager.directory(owner, job_id, restore=False), f'result-{tic}.json')
    result = json.loads(content)
    parent = job
    for _ in range(10):
        if not parent.get('parent_job'):
            break
        parent = manager.read(owner, parent['parent_job'])
    return job, parent, result, hashlib.sha256(content).hexdigest()


def source(manager, owner, job_id, tic, rank):
    job, parent, result, digest = source_result(manager, owner, job_id, tic)
    candidate = next((c for c in result['candidates'] if c['rank'] == rank), None)
    if candidate is None:
        raise ValueError('Signal not found.')
    return job, parent, result, candidate, digest


def eligible(result, candidate):
    from .catalog_policy import followup_eligible
    from .hunt import catalogued_binary
    from .vetting_policy import two_intact_transits
    vetting = candidate.get('vetting', {})
    # Investigating gathers missing evidence. Catalog outages cannot prevent
    # entry into that stage, and the deployed covariance decision must reach it.
    return (followup_eligible(candidate, catalogued_binary(result.get('tic'), candidate.get('period_days'))) and
            (vetting.get('status') == 'clear' or candidate.get('covariance_review', {}).get('alert') is True
             or (vetting.get('status') == 'not_evaluated' and two_intact_transits(vetting))))


def automatic_candidates(directory, result):
    """Route identical frozen-review event sequences once; preserve every fit.

    Half/double periods and phase-distinct companions remain separate. Unknown
    photometry prevents grouping rather than asserting an identity from periods.
    """
    from .reports import lane_data
    from .science import same_signal
    from .covariance.policy import REVIEW_VERSIONS
    from .timing_refinement import selected_candidates
    ordinary, groups, photons = [], [], {}
    for candidate in selected_candidates(result.get('candidates', [])):
        review = candidate.get('covariance_review', {})
        if review.get('version') not in REVIEW_VERSIONS or not eligible(result, candidate):
            ordinary.append(candidate)
            continue
        key = tuple(review.get('source_sectors') or result.get('reference_covered_sectors', []))
        if not key:
            ordinary.append(candidate)
            continue
        if photons.get(key) is None:
            try:
                data = lane_data(directory, result, candidate, None)
                if data is None:
                    from .cadence import read_curve
                    data = read_curve(directory, result['tic'])
                photons[key] = data['time_btjd']
            except (OSError, ValueError, KeyError):
                try:
                    from .cadence import read_table
                    data = read_table(directory / f"curve-{result['tic']}-covariance.npz")
                    photons[key] = data['time_btjd'] if set(data['sector']) == set(key) else None
                except (OSError, ValueError, KeyError):
                    photons[key] = None
        times = photons[key]
        previous = next((g for old_key, g in groups if old_key == key and times is not None
                         and same_signal(g[0], candidate, times)), None)
        if previous is None:
            groups.append((key, [candidate]))
        else:
            previous.append(candidate)
    strength = {'clear': 0, 'not_evaluated': 1, 'concern': 2}
    return ordinary + [{**min(group, key=lambda c: (strength.get(c.get('vetting', {}).get('status'), 3), c['rank'])),
                        '_related_ranks': sorted({r for c in group for r in
                                                  c.get('covariance_review', {}).get('event_group_ranks', [c['rank']])})}
                       for _key, group in groups]


def is_requested(record):
    return not record.get('automatic') or bool(record.get('user_requested'))


def admission_key(record, exploration=False):
    """Manual requests first, then automatic signals no catalog lists, then known
    candidates, then reruns that only name a known planet or false positive; every
    fourth automatic slot serves oldest work."""
    priority = record.get('priority', {})
    score = priority.get('review_score')
    qualified = isinstance(score, (int, float)) and not isinstance(score, bool) and math.isfinite(score)
    score = score if qualified else 0.
    tier = 2 if priority.get('covariance_alert') and qualified else 1 if priority.get('flux_status') == 'clear' else 0
    known = (0 if is_requested(record) or record.get('catalog_class') == 'unmatched'
             else 2 if record.get('catalog_class') in CATEGORIZED else 1)
    return (not is_requested(record), 0 if exploration else known, 0 if exploration else -tier,
            0 if exploration else -score, record.get('created_at', 0), record['id'])


def catalog_fields(candidate, tic):
    """What catalogs say a signal is, and which object, as a record caches it."""
    from .hunt import catalogued_binary
    kind, match = consensus(candidate, catalogued_binary(tic, candidate.get('period_days')))
    return {'catalog_class': kind, 'catalog_match': match, 'catalog_version': CLASS_VERSION}


_reclassified = False


def reclassify(manager):
    """Once per catalog policy, give each record its current catalog class and name. An
    automatic one already categorized (a known planet, false positive or catalogued binary)
    is dropped if it never ran, as create() and Second look's selection now refuse it, and
    rerun on saved evidence if it finished. Second look's TCEs are judged by the binary
    catalogs alone; a TOI investigation keeps its candidate."""
    global _reclassified
    if _reclassified:
        return
    deadline = time.monotonic() + .5
    for path in [*folder(SHARED_OWNER).glob('*.json'), *(root() / 'surveys').glob('*/investigations/*.json')]:
        if time.monotonic() >= deadline or manager.stopping.is_set():
            return
        try:
            record = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            continue
        if record.get('catalog_version') == CLASS_VERSION or record.get('deleting') or retired_automatic(record):
            continue
        owner = SHARED_OWNER if record['shared'] else path.parents[1].name
        if record.get('source_type') == 'catalog':
            seed = record.get('catalog_candidate', {})
            fields = (catalog_fields({'period_days': record.get('period_days')}, record['tic']) if seed.get('source') == 'TCE'
                      else {'catalog_version': CLASS_VERSION})
            if fields.get('catalog_class') != 'binary':
                fields = {'catalog_version': CLASS_VERSION}  # The report's own catalog checks stand.
        else:
            try:
                candidate = source(manager, owner, record['source_job'], record['tic'], record['rank'])[3]
                fields = catalog_fields(candidate, record['tic'])
            except (OSError, ValueError, KeyError):
                fields = {'catalog_version': CLASS_VERSION}  # The search is gone; keep what the record says.
        with manager.lock:
            try:
                record = json.loads(path.read_text())
            except FileNotFoundError:
                continue
            record.update(fields)
            if record.get('automatic') and record['catalog_class'] in CATEGORIZED:
                if record['state'] == 'queued' and not record.get('job_id') and not record.get('history'):
                    path.unlink()
                    continue
                if record['state'] in {'ready', 'needs_followup'}:
                    record.update(state='queued', message='Queued', job_id=None, retry_at=0, attempts=0)
            atomic_json(path, record)
    _reclassified = True


def create(manager, owner, job_id, tic, rank, automatic=False, *, _prepared=None):
    tic = tic_id(tic)
    with manager.lock:
        # Maintenance may share one immutable parse across all candidates, while
        # holding this same lock from source read through record publication.
        job, parent, result, candidate, digest = _prepared or source(manager, owner, job_id, tic, rank)
        if job['state'] != 'complete':
            raise ValueError('Wait for this search to finish.')
        storage_owner = SHARED_OWNER if job.get('shared') else identifier(owner)
        inv_id = str(uuid5(NAMESPACE_URL, f'exoplanet-world:investigation:{parent["id"]}:{tic}:{rank}'))
        path = folder(storage_owner) / f'{inv_id}.json'
        now = time.time()
        if path.exists():
            record = json.loads(path.read_text())
            # Repeated clicks never rerun evidence. New follow-up/recheck evidence
            # gets an immutable new attempt; a running attempt finishes first. A later
            # stage can rewrite the source search's result in place; its old hash
            # would fail every attempt with "evidence changed".
            if digest != record['source_hash'] and (job['created_at'] > record['source_created_at'] or job['id'] == record['source_job']):
                from .history_storage import changed
                changed(manager)
                record.update(source_job=job['id'], source_hash=digest, source_created_at=job['created_at'], updated_at=now,
                              period_days=candidate['period_days'], **catalog_fields(candidate, tic))
                if record['state'] not in ACTIVE or not record.get('job_id'):
                    record.update(state='queued', message='Queued', job_id=None, retry_at=0, attempts=0)
                atomic_json(path, record)
        else:
            if automatic and not eligible(result, candidate):
                return None
            from .history_storage import changed
            changed(manager)
            record = {'id': inv_id, 'tic': tic, 'rank': rank, 'parent_job': parent['id'], 'source_job': job['id'],
                      'source_hash': digest, 'source_created_at': job['created_at'], 'period_days': candidate['period_days'],
                      **catalog_fields(candidate, tic), 'shared': bool(job.get('shared')),
                      'state': 'queued', 'message': 'Queued', 'progress': 0, 'created_at': now, 'updated_at': now,
                      'attempts': 0, 'history': [], 'automatic': automatic}
            atomic_json(path, record)
        priority = {'flux_status': candidate.get('vetting', {}).get('status'),
                    'covariance_alert': candidate.get('covariance_review', {}).get('alert') is True,
                    'review_score': candidate.get('covariance_review', {}).get('score'),
                    'meaning': 'Work priority from a complete assessment; not a planet probability'}
        if record.get('priority') != priority or candidate.get('_related_ranks') != record.get('related_ranks'):
            record['priority'] = priority
            if candidate.get('_related_ranks'):
                record['related_ranks'] = candidate['_related_ranks']
            atomic_json(path, record)
        if not automatic:
            from .history_storage import changed
            changed(manager)
            if record.get('automatic') and not record.get('user_requested'):
                record['user_requested'] = True
                atomic_json(path, record)
            removal_path(owner, inv_id).unlink(missing_ok=True)
            # Account-only attribution. No initiating account identifiers leak into
            # the shared record or another account's export.
            contribution = root() / 'surveys' / identifier(owner) / 'investigation-contributions' / f'{inv_id}.json'
            if not contribution.exists():
                atomic_json(contribution, {'action': 'Requested investigation', 'at': now, 'source_job': job['id']})
        return public_record(manager, owner, record)


def create_catalog(manager, owner, name, observation_id=None):
    from .catalog_candidates import candidates
    from ..catalog_targets import planet_catalog_key
    choices = candidates(name)
    if len(choices) != 1 or planet_catalog_key(choices[0]['name']) != planet_catalog_key(name):
        raise ValueError('Choose the exact TOI candidate before starting an investigation.')
    return create_seeded(manager, owner, choices[0], observation_id)


def create_seeded(manager, owner, seed, observation_id=None, *, automatic=False, selection=None):
    """A private investigation at a given ephemeris: a TOI, or a SPOC TCE from Second look."""
    from .catalog_candidates import canonical_bytes
    owner = identifier(owner)
    signal_key = seed['name']
    if seed.get('source') == 'TCE':
        provenance = seed['provenance']
        signal_key += ':' + str(provenance.get('run')) + ':' + str(provenance.get('tceid'))
    inv_id = str(uuid5(NAMESPACE_URL, f'exoplanet-world:catalog-investigation:{owner}:{signal_key}:{seed["tic"]}'))
    with manager.lock:
        path = folder(owner) / f'{inv_id}.json'
        if seed.get('source') == 'TCE' and not path.exists():
            # Preserve pre-autonomy IDs for this exact published event, without
            # assuming that another run's planet ordinal is the same companion.
            legacy_id = str(uuid5(NAMESPACE_URL, f'exoplanet-world:catalog-investigation:{owner}:{seed["name"]}:{seed["tic"]}'))
            legacy = folder(owner) / f'{legacy_id}.json'
            if legacy.exists():
                existing = json.loads(legacy.read_text()).get('catalog_candidate', {}).get('provenance', {})
                if all(existing.get(k) == seed['provenance'].get(k) for k in ('run', 'tceid')):
                    path, inv_id = legacy, legacy_id
        if path.exists():
            record = json.loads(path.read_text())
            if record.get('deleting'):
                raise ValueError('Finish deleting this investigation before starting it again.')
        else:
            if owner != SHARED_OWNER and len(list(folder(owner).glob('*.json'))) >= 200:
                raise ValueError('Your candidate investigation library is full. Contact support.')
            now = time.time()
            record = {'id': inv_id, 'tic': seed['tic'], 'rank': 1, 'parent_job': None, 'source_job': None,
                      'source_type': 'catalog', 'catalog_candidate': seed,
                      'source_hash': hashlib.sha256(canonical_bytes(seed)).hexdigest(),
                      'source_created_at': seed['provenance']['checked_at'], 'period_days': seed['period_days'],
                      'catalog_class': 'unmatched' if seed.get('source') == 'TCE' else 'unresolved',
                      'shared': owner == SHARED_OWNER, 'state': 'queued', 'message': 'Queued',
                      'progress': 0, 'created_at': now, 'updated_at': now, 'attempts': 0, 'history': [], 'automatic': automatic}
            if selection:
                record['selection'] = selection
        if observation_id:
            origins = record.setdefault('observation_ids', [])
            reference = identifier(observation_id)
            if reference not in origins and len(origins) < 200:
                origins.append(reference)
        atomic_json(path, record)
        removal_path(owner, inv_id).unlink(missing_ok=True)
        return public_record(manager, owner, record)


def retry(manager, owner, investigation_id):
    with manager.lock:
        record = read(owner, investigation_id)
        if record.get('deleting'):
            raise ValueError('Finish deleting this investigation before starting it again.')
        waiting_retry = record['state'] == 'queued' and not record.get('job_id') and record.get('retry_at', 0) > time.time()
        if record['state'] in ACTIVE and not waiting_retry:
            return public_record(manager, owner, record)
        if time.time() - record['updated_at'] < 60:
            raise ValueError('Wait a minute before retrying.')
        if retired_automatic(record):
            record['automatic'] = False  # An explicit request can resume saved evidence.
        record.update(state='queued', message='Queued', job_id=None, retry_at=0, attempts=0,
                      refresh_catalogs=True, updated_at=time.time())
        atomic_json(path_for(owner, investigation_id), record)
        return record


def scan_completed(manager):
    """Visit every completed search without monopolizing the assignment lock."""
    deadline = time.monotonic() + .25
    with manager.lock:
        # The index captures atomic job updates. A bounded cursor avoids walking
        # historical job directories while holding the supervisor's pause lock.
        # A new process revisits history in batches; create() is idempotent.
        updated, job_id = getattr(manager, '_investigation_cursor', (0., ''))
        with ledger.connection() as db:
            completed = [dict(row) for row in db.execute('''
                SELECT id, updated, path, payload FROM jobs
                WHERE state='complete' AND operation NOT IN ('investigate','render')
                  AND (updated>? OR (updated=? AND id>?))
                ORDER BY updated,id LIMIT 100''', (updated, updated, job_id))]
    for row in completed:
        with manager.lock:
            if manager.stopping.is_set():
                return
            # A job may change between the indexed snapshot and this short lock.
            try:
                job = manager.read(json.loads(row['payload'])['owner'], row['id'])
            except FileNotFoundError:
                # Deletion between batches is legitimate; the cursor must not
                # leave all later searches behind a stale indexed path.
                manager._investigation_cursor = (row['updated'], row['id'])
                continue
            if job['state'] != 'complete':
                manager._investigation_cursor = (row['updated'], row['id'])
                continue
            from .compression import result_names
            for name in result_names(Path(row['path']).parent):
                result_path = Path(row['path']).parent / name
                tic = result_path.stem.removeprefix('result-')
                job, parent, result, digest = source_result(manager, job['owner'], job['id'], tic)
                for candidate in automatic_candidates(result_path.parent, result):
                    create(manager, job['owner'], job['id'], result['tic'], candidate['rank'], automatic=True,
                           _prepared=(job, parent, result, candidate, digest))
            manager._investigation_cursor = (row['updated'], row['id'])
        if time.monotonic() >= deadline:
            break


def maintain(manager):
    """Admit up to the existing server pool's capacity, one per maintenance pass."""
    from .survey import enabled, reclassify_entries
    scan_completed(manager)
    reclassify(manager)
    reclassify_entries(manager, time.monotonic() + .5)
    with manager.lock:
        if manager.stopping.is_set():
            return False
        paths = [*folder(SHARED_OWNER).glob('*.json'), *(root() / 'surveys').glob('*/investigations/*.json')]
        for path in paths:
            record = json.loads(path.read_text())
            if record.get('deleting'):
                continue
            owner = SHARED_OWNER if record['shared'] else path.parents[1].name
            retired = retired_automatic(record)
            if record.get('job_id'):
                job = manager.read(owner, record['job_id'])
                if job['state'] not in ACTIVE and not any(h['job_id'] == job['id'] for h in record['history']):
                    from .compression import stored_bytes, stored_exists
                    directory = manager.directory(owner, job['id'], restore=False)
                    report = json.loads(stored_bytes(directory, 'investigation.json')) if stored_exists(directory, 'investigation.json') else {}
                    stale = not retired and job['source_hash'] != record['source_hash']
                    # Remote maintenance is a dependency wait, not three failed
                    # science attempts. Catalog snapshots supply shared backoff.
                    external_wait = report.get('retryable') and report.get('retry_kind') == 'catalog'
                    needs_retry = not retired and (external_wait or (not report or report.get('retryable', False)) and record['attempts'] < 3)
                    record.update(state='queued' if stale or needs_retry else report.get('state', 'needs_followup'),
                                  message='Queued' if stale else (report.get('retry_reason') if needs_retry else None)
                                          or report.get('issue', 'Checks could not finish. Contact support.'),
                                  catalog_class=report.get('catalog_class', record['catalog_class']),
                                  science_state=report.get('science_state'),
                                  progress=100, updated_at=time.time(),
                                  retry_at=0 if stale else max(time.time() + 3600, report.get('retry_at', 0)) if needs_retry else 0)
                    if stale:
                        record['attempts'] = 0
                    record['history'].append({'job_id': job['id'], 'at': time.time(), 'source_job': job['source_job'], 'source_hash': job['source_hash']})
                    if stale or needs_retry:
                        record['job_id'] = None
                    from .history_storage import changed
                    changed(manager)
                    atomic_json(path, record)
            if retired and record['state'] in ACTIVE and not record.get('job_id'):
                record.update(state='needs_followup', message='Automatic review discontinued.', retry_at=0,
                              pause_reason=None, updated_at=time.time())
                atomic_json(path, record)
        if (manager.stopping.is_set() or not enabled()
                or len(ledger.jobs(operation='investigate', state=ACTIVE, limit=manager.worker_count)) >= manager.worker_count):
            return False
        # The ledger already allocates a bounded round-robin investigation slot.
        # A permanent survey backlog must not veto its admission forever.
        scheduler_path = root() / 'investigation-scheduler.json'
        scheduler = json.loads(scheduler_path.read_text()) if scheduler_path.exists() else {'admissions': 0}
        exploration = (scheduler.get('automatic_admissions', 0) + 1) % 4 == 0
        records = sorted(((json.loads(path.read_text()), path) for path in paths),
                         key=lambda item: admission_key(item[0], exploration))
        admission_deadline = time.monotonic() + 1.
        dependency_waits = 0
        for record, path in records:
            if time.monotonic() >= admission_deadline or dependency_waits >= 16:
                break
            if record.get('deleting') or retired_automatic(record):
                continue
            owner = SHARED_OWNER if record['shared'] else path.parents[1].name
            # Reassess both incomplete and previously ready reports once under
            # a qualified method revision. An old clean label cannot bypass new
            # source/alias requirements. Immutable earlier reports stay visible.
            if (record['state'] in {'needs_followup', 'ready'} and record.get('history')
                    and record.get('pipeline_version', 0) < INVESTIGATION_VERSION):
                from .compression import stored_exists
                previous = manager.directory(owner, record['history'][-1]['job_id'], restore=False)
                if stored_exists(previous, 'investigation.json'):
                    record.update(state='queued', job_id=None, retry_at=0, attempts=0)
            if record['state'] != 'queued' or record.get('job_id') or record.get('retry_at', 0) > time.time():
                continue
            if record.get('source_type') == 'catalog':
                request = {'source': 'auto', 'sectors': [], 'period_min': .5, 'period_max': 15,
                           'trend_days': 2, 'mask_known': False, 'source_type': 'catalog',
                           'catalog_candidate': record['catalog_candidate']}
            else:
                parent = manager.read(owner, record['source_job'])
                request = {k: parent[k] for k in ('source', 'sectors', 'period_min', 'period_max', 'trend_days', 'mask_known')}
            from .history_storage import compacted
            reusable = next((h['job_id'] for h in reversed(record['history'])
                             if h.get('source_hash') == record['source_hash']
                             and not compacted(manager.read(owner, h['job_id']))), None)
            try:
                job = manager.create(owner, {**request, 'targets': [record['tic']], 'survey': True, 'shared': record['shared'],
                    'operation': 'investigate', 'investigation_id': record['id'], 'rank': record['rank'],
                    'source_job': record['source_job'], 'source_hash': record['source_hash'],
                    'reuse_job': reusable,
                    'refresh_catalogs': record.get('refresh_catalogs', False),
                    'refresh_inputs': record.get('refresh_inputs', False),
                    'investigation_version': INVESTIGATION_VERSION,
                    'parent_job': record['parent_job']})
            except CapacityError as exc:
                from .retention import DetailsPending
                # A full details queue is ordinary queueing, not a storage fault needing support.
                reason = 'queue' if isinstance(exc, DetailsPending) else 'storage'
                if record.get('pause_reason') != reason:  # once per wait, not on every retry
                    logging.warning('Investigation %s waiting (%s): %s', record['id'], reason, exc)
                record.update(pause_reason=reason, message='Queued' if reason == 'queue' else 'Waiting for storage space',
                              retry_at=time.time() + 300)
                atomic_json(path, record)
                if reason == 'queue':
                    # One expired source must not prevent a later case with
                    # retained photons from using the investigation slot.
                    dependency_waits += 1
                    continue
                return False
            record.update(job_id=job['id'], attempts=record['attempts'] + 1, updated_at=time.time(), pause_reason=None, retry_at=0,
                          pipeline_version=INVESTIGATION_VERSION, refresh_catalogs=False, refresh_inputs=False)
            atomic_json(path, record)
            atomic_json(scheduler_path, {'admissions': scheduler['admissions'] + 1, 'updated_at': time.time(),
                                         'automatic_admissions': scheduler.get('automatic_admissions', 0) + (not is_requested(record)),
                                         'last_investigation': record['id'],
                                         'lane': 'oldest_pending' if exploration else 'complete_assessment_priority'})
            return True
        return False
