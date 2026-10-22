"""Bounded, auditable repairs of saved checks without repeating the BLS search."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time

from .archive import ArchiveError, atomic_json, known_signals, root, star_details
from .manager import SHARED_OWNER

VERSION = 2


def reconcile(manager, state):
    from .survey import directory, summarize
    for path in manager.all_jobs():
        job = json.loads(path.read_text())
        if not job.get('shared') or job.get('operation') != 'recheck':
            continue
        entry_path = directory(SHARED_OWNER) / 'entries' / f"{job['parent_key']}.json"
        if not entry_path.exists():
            continue
        entry = json.loads(entry_path.read_text())
        if entry['job_id'] != job['parent_job']:
            continue
        history = entry.get('rechecks', [])
        recorded = any(item['id'] == job['id'] for item in history)
        if job['state'] in {'queued', 'running', 'paused'}:
            state.update(active_job=job['id'], active_key=job['parent_key'])
            return
        if not recorded:
            result_path = path.parent / f"result-{entry['tic']}.json"
            result = json.loads(result_path.read_text()) if result_path.exists() else None
            entry['rechecks'] = history + [{'id': job['id'], 'state': job['state'],
                                           'completed_at': job.get('completed_at', time.time())}]
            # Pending remote catalogs retry daily; permanently absent stellar
            # properties are revisited weekly. Neither loops once per new star.
            missing_catalog = not result or any(c['status'] != 'checked' for c in result.get('known', {}).get('checks', []))
            entry['recheck_after'] = time.time() + (86400 if missing_catalog else 7 * 86400)
            if job.get('monitoring_policy_version'):
                entry['monitoring_policy_attempted'] = job['monitoring_policy_version']
            if result:
                entry.update(latest_recheck=job['id'], recheck_version=VERSION,
                             signals=summarize({'results': [result]}))
                if result.get('recheck', {}).get('policy_updated_ranks'):
                    entry['watch_checked_at'] = 0  # Newly retained signals get the next bounded data check.
            atomic_json(entry_path, entry)
        if state.get('active_job') == job['id']:
            state.update(active_job=None, message='Finding the next light curve')


def schedule(manager, state):
    from .survey import directory
    from .limits import CapacityError, RETRY_SECONDS
    from .vetting_policy import needs_update, VERSION as POLICY_VERSION
    # At most one repair per minute, with the same process/storage/priority limits
    # as searches. Prefer unresolved signals over already-screened history.
    if state.get('next_recheck', 0) > time.time():
        return False
    entries = [(p, json.loads(p.read_text())) for p in (directory(SHARED_OWNER) / 'entries').glob('*.json')]
    entries.sort(key=lambda item: (not any(s.get('flux_status') == 'not_evaluated' for s in item[1].get('signals', [])),
                                   item[1].get('recheck_after', 0), item[1].get('completed_at', 0)))
    for path, entry in entries:
        if entry.get('state') != 'complete':
            continue
        basis = entry.get('latest_recheck', entry['job_id'])
        folder = manager.directory(SHARED_OWNER, basis)
        result_file = folder / f"result-{entry['tic']}.json"
        if not result_file.exists():
            continue
        result = json.loads(result_file.read_text())
        policy_update = needs_update(result)
        first_policy_attempt = policy_update and entry.get('monitoring_policy_attempted', 0) < POLICY_VERSION
        if not first_policy_attempt and entry.get('recheck_after', 0) > time.time():
            continue
        checks = result.get('known', {}).get('checks', [])
        missing_catalog = any(c['status'] != 'checked' for c in checks)
        incomplete_flux = any(c.get('vetting', {}).get('status') == 'not_evaluated' for c in result.get('candidates', []))
        if (not policy_update and result.get('known', {}).get('lookup_version', 0) >= 2 and result.get('vetting_version', 0) >= 2
                and not entry.get('latest_recheck') and result.get('created_at', 0) > time.time() - 86400):
            continue
        # Results without retained photometry/catalog provenance are legacy
        # evidence, not automatically reinterpreted by this repair pass.
        if not checks or not (folder / f"curve-{entry['tic']}.csv").exists() or not (missing_catalog or incomplete_flux or policy_update):
            continue
        parent = manager.read(SHARED_OWNER, entry['job_id'])
        request = {k: parent[k] for k in ('targets', 'sectors', 'source', 'period_min', 'period_max', 'trend_days', 'mask_known')}
        try:
            job = manager.create(SHARED_OWNER, {**request, 'survey': True, 'shared': True, 'operation': 'recheck',
                'parent_job': parent['id'], 'parent_key': path.stem, 'recheck_basis': basis,
                'monitoring_policy_version': POLICY_VERSION})
        except CapacityError as exc:
            state.update(state='waiting', wait_reason='storage', message=str(exc), next_check=time.time() + RETRY_SECONDS)
            return True
        state.update(active_job=job['id'], active_key=path.stem, next_recheck=time.time() + 60,
                     message=f"Retrying saved checks for TIC {entry['tic']}")
        return True
    return False


def refresh_matches(result):
    from .catalog_policy import period_matches
    for candidate in result['candidates']:
        candidate['matches'] = period_matches(candidate['period_days'], result['known']['signals'])
        flags = [f for f in candidate.get('flags', []) if f not in {
            'Period or harmonic matches a catalogued signal', 'Some known-object catalogs could not be checked'}]
        if candidate['matches']:
            flags.append('Period or harmonic matches a catalogued signal')
        if any(c['status'] != 'checked' for c in result['known']['checks']):
            flags.append('Some known-object catalogs could not be checked')
        candidate['flags'] = flags


def run(directory, request, progress):
    from .reports import build_reports, VETTING_VERSION
    from .vetting_policy import apply, POLICY
    target = request['targets'][0]
    result_path = directory / f'result-{target}.json'
    if not result_path.exists():
        parent = root() / 'shared' / 'jobs' / request['recheck_basis']
        original = parent / f'result-{target}.json'
        result = json.loads(original.read_text())
        previous_policy_ranks = {c['rank'] for c in result['candidates']
                                 if any(check.get('policy') == POLICY for check in c.get('vetting', {}).get('checks', []))}
        progress(5, 'Retrying catalog and stellar lookups', 'catalogs')
        previous_known = result.get('known', {})
        result['known'] = known_signals(target, request['sectors'])
        unavailable = {c['source'] for c in result['known']['checks'] if c['status'] != 'checked'}
        # Preserve previous positive matches during an outage; never convert an
        # unavailable catalog into evidence that a previously reported object vanished.
        for item in previous_known.get('signals', []):
            source = 'TCE (selected sectors)' if item['source'] == 'TCE' else item['source']
            if source in unavailable and not any((r['source'], r['name']) == (item['source'], item['name']) for r in result['known']['signals']):
                result['known']['signals'].append({**item, 'retained_from_previous_check': True})
        refresh_matches(result)
        star = result.get('star', {})
        try:
            current = star_details([target]).get(target, {})
            # An incomplete/new response must not erase previous finite inputs.
            star = {**star, **{k: v for k, v in current.items() if v is not None}}
            stellar_status = 'checked' if current else 'unavailable'
        except ArchiveError:
            stellar_status = 'unavailable'
        incomplete = any(c.get('vetting', {}).get('status') == 'not_evaluated' for c in result['candidates'])
        rerun_flux = incomplete and (result.get('vetting_version', 0) < VETTING_VERSION or star != result.get('star', {}))
        result['star'] = star
        # Immutable search inputs and original source remain independently
        # downloadable. Never hard-link a file that build_reports overwrites.
        for pattern in ('curve-*.csv', 'heldout-*.csv', 'prediction-*.json', 'source/**/*.py', 'search-source/**/*.py', 'followup-source/**/*.py', 'figure-*.png'):
            for source in parent.glob(pattern):
                if rerun_flux and source.name.startswith('figure-') and '-joint-' not in source.name:
                    continue
                relative = source.relative_to(parent)
                if rerun_flux and relative.parts[0] == 'source':
                    relative = Path('search-source') / Path(*relative.parts[1:])
                dest = directory / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists():
                    os.link(source, dest)
        if rerun_flux:
            progress(35, 'Completing available light-curve tests', 'vetting')
            result.pop('report_error', None)
            build_reports(directory, result)
        for candidate in result['candidates']:
            apply(candidate.setdefault('vetting', {}))
        # build_reports also applies the policy when stellar inputs improve.
        updated_ranks = [c['rank'] for c in result['candidates'] if c['rank'] not in previous_policy_ranks
                         and any(check.get('policy') == POLICY for check in c['vetting'].get('checks', []))]
        sources = {}
        for source in Path(__file__).parent.glob('*.py'):
            dest = directory / 'recheck-source' / 'app' / 'discovery' / source.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            (dest.parent.parent / '__init__.py').touch()
            dest.write_bytes(source.read_bytes())
            sources[source.name] = hashlib.sha256(dest.read_bytes()).hexdigest()
        result['recheck'] = {'version': VERSION, 'checked_at': time.time(), 'original_search': request['parent_job'],
                             'basis': request['recheck_basis'], 'basis_sha256': hashlib.sha256(original.read_bytes()).hexdigest(),
                             'flux_recomputed': rerun_flux, 'stellar_lookup': stellar_status, 'source_sha256': sources,
                             'monitoring_policy': POLICY, 'policy_updated_ranks': updated_ranks,
                             'scope': 'Catalog and flux checks at the original detected periods; no new period search.'}
        atomic_json(directory / 'original-result.json', json.loads(original.read_text()))
        atomic_json(result_path, result)
    atomic_json(directory / 'outcome.json', {'state': 'complete', 'message': 'Saved checks updated', 'completed_at': time.time()})
