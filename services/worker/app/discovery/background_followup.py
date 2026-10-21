"""Immutable follow-up jobs for new observations of a shared search."""
from __future__ import annotations

import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import time

from .archive import atomic_json, root
from .limits import CapacityError, RETRY_SECONDS
from .manager import SHARED_OWNER


def reconcile(manager, state):
    """Recover scheduled/completed work even across a crash between ledger writes."""
    from .survey import directory
    for path in manager.all_jobs():
        job = json.loads(path.read_text())
        if not job.get('shared') or job.get('operation') != 'followup':
            continue
        entry_path = directory(SHARED_OWNER) / 'entries' / f"{job['parent_key']}.json"
        if not entry_path.exists():
            continue
        entry = json.loads(entry_path.read_text())
        if entry['job_id'] != job['parent_job']:
            continue
        history = entry.get('followups', [])
        if any(item['id'] == job['id'] for item in history):
            # The history write can survive a crash before the cursor write.
            # Never let advance() treat that completed child as a new search.
            if state.get('active_job') == job['id']:
                state.update(active_job=None, message='Finding the next light curve')
            continue
        if job['state'] in {'queued', 'running', 'paused'}:
            state.update(active_job=job['id'], active_key=job['parent_key'])
            return
        result_path = path.parent / f"result-{entry['tic']}.json"
        followup = json.loads(result_path.read_text()).get('followup', {}) if result_path.exists() else {}
        measured = [item['sector'] for item in followup.get('sectors', [])]
        entry['followups'] = history + [{'id': job['id'], 'state': job['state'], 'sectors': job['sectors'],
                                       'measured_sectors': measured, 'completed_at': job.get('completed_at', time.time())}]
        entry['new_sectors'] = sorted(set(entry.get('new_sectors', [])) - set(measured))
        entry['followup_retry_at'] = time.time() + 86400 if followup.get('errors') or not measured else 0
        if measured:
            entry['latest_followup'] = job['id']
        atomic_json(entry_path, entry)
        if state.get('active_job') == job['id']:
            state.update(active_job=None, message='Finding the next light curve')


def schedule(manager, state):
    """Follow-up has priority over starting a new star, with one shared job at a time."""
    from .survey import directory, needs_review
    paths = sorted((directory(SHARED_OWNER) / 'entries').glob('*.json'), key=lambda p: p.stat().st_mtime)
    for path in paths:
        entry = json.loads(path.read_text())
        if not entry.get('new_sectors') or entry.get('followup_retry_at', 0) > time.time():
            continue
        if not any(needs_review(signal) for signal in entry.get('signals', [])):
            continue
        parent = manager.read(SHARED_OWNER, entry['job_id'])
        sectors = sorted(set(entry['new_sectors']))[:2]
        request = {key: parent[key] for key in ('targets', 'source', 'period_min', 'period_max', 'trend_days', 'mask_known')}
        try:
            job = manager.create(SHARED_OWNER, {**request, 'sectors': sectors, 'survey': True, 'shared': True,
                'operation': 'followup', 'parent_job': parent['id'], 'parent_key': path.stem})
        except CapacityError as exc:
            state.update(state='waiting', wait_reason='storage', message=str(exc), next_check=time.time() + RETRY_SECONDS)
            return True
        state.update(active_job=job['id'], active_key=path.stem,
                     message=f"Checking new observations for TIC {entry['tic']}")
        return True
    return False


def run(directory, request, progress):
    from .followup import check_other_sectors
    target = request['targets'][0]
    parent = root() / 'shared' / 'jobs' / request['parent_job']
    result = json.loads((parent / f'result-{target}.json').read_text())
    # Preserve original plots, cadences and source without duplicating disk blocks.
    # job.json, private reviews and prior follow-up measurements are never copied.
    for pattern in ('curve-*.csv', 'figure-*.png', 'source/**/*.py'):
        for source in parent.glob(pattern):
            destination = directory / source.relative_to(parent)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                os.link(source, destination)
    sources = {}
    for source in Path(__file__).parent.glob('*.py'):
        destination = directory / 'followup-source' / 'app' / 'discovery' / source.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        (destination.parent.parent / '__init__.py').touch()
        shutil.copyfile(source, destination)
        sources[source.name] = hashlib.sha256(destination.read_bytes()).hexdigest()
    progress(10, 'Measuring new observations at recorded transit times', 'followup')
    check_other_sectors(directory, result, sectors=request['sectors'])
    result['followup'].update(source_sha256=sources, measured_at=time.time(), original_search=request['parent_job'],
        software={name: version(name) for name in ('astropy', 'lightkurve', 'numpy', 'scipy')})
    atomic_json(directory / f'result-{target}.json', result)
    success = bool(result['followup'].get('sectors'))
    atomic_json(directory / 'outcome.json', {'state': 'complete' if success else 'failed',
        'message': 'Follow-up measurements saved' if success else 'Follow-up unavailable; will retry later', 'completed_at': time.time()})
