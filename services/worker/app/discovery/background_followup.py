"""Immutable follow-up jobs for new observations of a shared search."""
from __future__ import annotations

import hashlib
from importlib.metadata import version
import json
import logging
import os
from pathlib import Path
import shutil
import time

from .archive import atomic_json, root
from . import ledger
from .limits import CapacityError, RETRY_SECONDS
from .retention import DetailsPending
from .manager import SHARED_OWNER


def reconcile(manager, state):
    """Recover scheduled/completed work even across a crash between ledger writes."""
    from .survey import directory
    if state.get('active_job'):
        try:
            active = manager.read(SHARED_OWNER,state['active_job'])
            if active.get('operation') == 'followup' and active.get('state') not in {'queued','running','paused'}:
                state.update(active_job=None,message='Finding the next light curve')
        except FileNotFoundError:
            pass
    for item in ledger.jobs(shared=True, operation='followup', pending_reconcile=True):
        path, job = Path(item['path']), item['data']
        entry_path = directory(SHARED_OWNER) / 'entries' / f"{job['parent_key']}.json"
        if not entry_path.exists():
            continue
        entry = json.loads(entry_path.read_text())
        if entry['job_id'] != job['parent_job']:
            # Initial follow-up may belong to a repaired reference review.
            # The durable survey entry still identifies the original search.
            ancestor, visited = job['parent_job'], set()
            while ancestor and ancestor not in visited and ancestor != entry['job_id']:
                visited.add(ancestor)
                try:
                    ancestor = manager.read(SHARED_OWNER, ancestor).get('parent_job')
                except FileNotFoundError:
                    ancestor = None
            if ancestor != entry['job_id']:
                continue
        history = entry.get('followups', [])
        if any(item['id'] == job['id'] for item in history):
            # The history write can survive a crash before the cursor write.
            # Never let advance() treat that completed child as a new search.
            if state.get('active_job') == job['id']:
                state.update(active_job=None, message='Finding the next light curve')
            ledger.mark_reconciled(job['id'])
            continue
        if job['state'] in {'queued', 'running', 'paused'}:
            state.update(active_job=job['id'], active_key=job['parent_key'])
            continue
        result_path = path.parent / f"result-{entry['tic']}.json"
        from .compression import result_bytes
        try:
            followup = json.loads(result_bytes(path.parent, result_path.name)).get('followup', {})
        except FileNotFoundError:
            followup = {}
        measured = [item['sector'] for item in followup.get('sectors', [])]
        entry['followups'] = history + [{'id': job['id'], 'state': job['state'], 'sectors': job['sectors'],
                                       'measured_sectors': measured, 'completed_at': job.get('completed_at', time.time())}]
        entry['new_sectors'] = sorted(set(entry.get('new_sectors', [])) - set(measured))
        entry['followup_retry_at'] = time.time() + 86400 if followup.get('errors') or not measured else 0
        entry['initial_followup_pending'] = False
        if measured:
            entry['latest_followup'] = job['id']
        atomic_json(entry_path, entry)
        manager.completed_stages(job)
        ledger.mark_reconciled(job['id'])
        if state.get('active_job') == job['id']:
            state.update(active_job=None, message='Finding the next light curve')


def schedule(manager, state):
    """Follow-up has priority over starting a new star, with one shared job at a time."""
    from .manager import QueueFull
    from .survey import directory, needs_review, read_entry
    paths = ledger.entry_paths(SHARED_OWNER, due='followup', limit=100)
    entries = [(path, read_entry(path)) for path in paths]
    entries.sort(key=lambda item: not any(s.get('catalog_class') == 'unresolved' for s in item[1].get('signals', [])))
    for path, entry in entries:
        if not (entry.get('new_sectors') or entry.get('initial_followup_pending')) or entry.get('followup_retry_at', 0) > time.time():
            continue
        if not any(needs_review(signal) for signal in entry.get('signals', [])):
            continue
        if ledger.jobs(parent=entry['job_id'], operation='followup', state={'queued','running','paused'}):
            continue
        parent = manager.read(SHARED_OWNER, entry['job_id'])
        sectors = sorted(set(entry.get('new_sectors', [])))[:2] or parent['sectors']
        request = {key: parent[key] for key in ('targets', 'source', 'period_min', 'period_max', 'trend_days', 'mask_known')}
        try:
            job = manager.create(SHARED_OWNER, {**request, 'sectors': sectors, 'survey': True, 'shared': True,
                'operation': 'followup', 'parent_job': parent['id'], 'parent_key': path.stem,
                'checks_job': entry.get('latest_recheck', parent['id']), 'initial_followup': bool(entry.get('initial_followup_pending'))})
        except DetailsPending:
            # The dependency rebuild is already queued. Only this target waits;
            # unrelated searches must not inherit a global storage backoff.
            entry['followup_retry_at'] = time.time()+60
            atomic_json(path, entry)
            continue
        except CapacityError as exc:
            state.update(state='waiting', wait_reason='storage', message=str(exc), next_check=time.time() + RETRY_SECONDS)
            return True
        except QueueFull:
            # The queue's own limit can be lower than the survey's guard when helpers
            # reserve slots; nothing is scheduled and the rest of maintenance continues.
            return False
        entry['followup_retry_at'] = time.time()+60
        atomic_json(path,entry)
        state.update(active_job=state.get('active_job') or job['id'], active_key=state.get('active_key') or path.stem,
                     message=f"Checking new observations for TIC {entry['tic']}")
        return True
    return False


def run(directory, request, progress):
    """Measure every manual-search target, retaining useful evidence on partial failure."""
    from .manager import DiscoveryManager
    parent = DiscoveryManager().directory(request['owner'],request['parent_job'])
    results,errors = [],{}
    for index,target in enumerate(request['targets']):
        def update(percent,message,stage='followup'):
            progress(int((index*100+percent)/len(request['targets'])),f'TIC {target} · {message}',stage)
        try:
            result = _run_target(directory,{**request,'targets':[target]},update)
        except Exception:
            logging.exception('Follow-up measurement failed for TIC %s',target)
            errors[target] = 'Additional-sector measurements could not finish. Original evidence is retained.'
            result_path = parent/f'result-{target}.json'
            if not result_path.exists(): continue
            result = json.loads(result_path.read_text())
            result['followup'] = {'status':'unavailable','reason':errors[target],'sectors':[]}
            # Source verification can still use retained original photometry.
            for pattern in (f'curve-{target}*.csv',f'curve-{target}*.npz',f'curve-{target}*.meta.json','source-reference.json','*-source-reference.json'):
                for source in parent.glob(pattern):
                    destination=directory/source.name
                    if not destination.exists(): os.link(source,destination)
            atomic_json(directory/f'result-{target}.json',result)
        results.append(result)
    finish(directory,results,errors)


def _run_target(directory, request, progress):
    from .followup import check_other_sectors
    target = request['targets'][0]
    completed = directory / f'result-{target}.json'
    if completed.exists():
        return json.loads(completed.read_text())  # Recover a crash after saving measurements.
    from .manager import DiscoveryManager
    parent = DiscoveryManager().directory(request['owner'], request['parent_job'])
    result = json.loads((parent / f'result-{target}.json').read_text())
    eligible_ranks = None
    if request.get('checks_job') and request['checks_job'] != request['parent_job']:
        from .catalog_policy import followup_eligible
        from .hunt import catalogued_binary
        from .timing_refinement import selected_candidates
        from .compression import restore
        checked_directory = parent.parent / request['checks_job']
        restore(checked_directory)
        checked = json.loads((checked_directory / f'result-{target}.json').read_text())
        eligible_ranks = {c['rank'] for c in selected_candidates(checked['candidates'])
                          if followup_eligible(c, catalogued_binary(target, c.get('period_days')))}
        result = checked
        parent = checked_directory
    # Preserve original plots, cadences and source without duplicating disk blocks.
    # job.json, private reviews and prior follow-up measurements are never copied.
    for pattern in ('curve-*.csv', 'curve-*.npz', '*.meta.json', 'figure-*.png', 'source/**/*.py', 'source-reference.json', '*-source-reference.json'):
        for source in parent.glob(pattern):
            if '-joint-' in source.name:
                continue
            destination = directory / source.relative_to(parent)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                os.link(source, destination)
    retained = retain_sectors(directory, parent, result, request)
    from .evidence import snapshot_source
    provenance = {}
    snapshot_source(directory, provenance, folder='followup-source')
    progress(10, 'Measuring new observations at recorded transit times', 'followup')
    check_other_sectors(directory, result, sectors=None if request.get('initial_followup') else request['sectors'], eligible_ranks=eligible_ranks)
    result['followup']['checks_job'] = request.get('checks_job', request['parent_job'])
    result['followup']['retained_sectors'] = retained
    progress(70, 'Combining observations and checking period alternatives', 'followup')
    from .joint import add_joint_report
    add_joint_report(directory, result)
    result['followup'].update(**provenance, measured_at=time.time(), original_search=request['parent_job'],
        software={name: version(name) for name in ('astropy', 'lightkurve', 'numpy', 'scipy')})
    atomic_json(directory / f'result-{target}.json', result)
    return result


def finish(directory, results, errors=None):
    results = [results] if isinstance(results,dict) else results
    success = any(bool(result['followup'].get('sectors')) or result['followup'].get('status') in {'not_requested','not_applicable','no_additional_sectors','waiting_for_data'} for result in results)
    atomic_json(directory / 'outcome.json', {'state': 'complete' if success else 'failed',
        'message': 'Follow-up measurements saved' if success else 'Follow-up unavailable; original evidence retained',
        'errors':errors or {},'completed_at':time.time()})


def retain_sectors(directory, parent, result, request):
    """Bounded reuse of earlier measurements, always reserving room for new data."""
    from .survey import directory as survey_directory
    from .joint import MAX_SECTORS
    training = {int(p['sector']) for p in result['products']}
    reserved = training | set(request['sectors'])
    entry_path = survey_directory(SHARED_OWNER) / 'entries' / f"{request['parent_key']}.json"
    entry = json.loads(entry_path.read_text()) if entry_path.exists() else {}
    jobs = [parent] + [parent.parent / item['id'] for item in entry.get('followups', [])]
    available = {}
    for folder in jobs:
        path = folder / f"result-{result['tic']}.json"
        if not path.exists():
            continue
        previous = json.loads(path.read_text())
        for measurement in previous.get('followup', {}).get('sectors', []):
            sector = int(measurement['sector'])
            file = folder / f"heldout-{result['tic']}-{sector}.npz"
            if not file.exists(): file = file.with_suffix('.csv')
            if sector not in reserved and file.exists():
                available[sector] = (file, measurement.get('product'))
    # Maximize separation from the original/new and already retained sectors.
    selected, retained = [], []
    while available and len(reserved) + len(selected) < MAX_SECTORS:
        sector = max(available, key=lambda s: (min(abs(s - old) for old in reserved | set(selected)), -s))
        selected.append(sector)
        source, product = available.pop(sector)
        destination = directory / source.name
        if not destination.exists():
            os.link(source, destination)
        meta = source.with_suffix('.meta.json')
        if meta.exists() and not (directory/meta.name).exists(): os.link(meta,directory/meta.name)
        # Product identifiers/hashes and the originating job remain auditable.
        yield_entry = {'sector': sector, 'job': source.parent.name, 'file': source.name, 'product': product}
        retained.append(yield_entry)
    return {'used': retained, 'not_combined': sorted(available)}
