"""Bounded, auditable repairs of saved checks without repeating the BLS search."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time

from .archive import ArchiveError, atomic_json, known_signals, root, star_details
from .manager import SHARED_OWNER
from . import ledger


def missing_catalog(result):
    all_screened = all(c.get('vetting', {}).get('status') == 'concern' for c in result.get('candidates', []))
    return any(check.get('status') != 'checked' and not (all_screened and check.get('source') == 'TCE (selected sectors)' and check.get('status') == 'not_requested')
               for check in result.get('known', {}).get('checks', []))

VERSION = 3


def reconcile(manager, state):
    from .survey import directory, summarize
    if state.get('active_job'):
        try:
            active = manager.read(SHARED_OWNER,state['active_job'])
            if active.get('operation') == 'recheck' and active.get('state') not in {'queued','running','paused'}:
                state.update(active_job=None,message='Finding the next light curve')
        except FileNotFoundError:
            pass
    for item in ledger.jobs(shared=True, operation='recheck', pending_reconcile=True):
        path, job = Path(item['path']), item['data']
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
            continue
        if not recorded:
            result_path = path.parent / f"result-{entry['tic']}.json"
            from .compression import result_bytes
            try:
                result = json.loads(result_bytes(path.parent, result_path.name))
            except FileNotFoundError:
                result = None
            entry['rechecks'] = history + [{'id': job['id'], 'state': job['state'],
                                           'completed_at': job.get('completed_at', time.time())}]
            # Pending remote catalogs retry daily; permanently absent stellar
            # properties are revisited weekly. Neither loops once per new star.
            missing = not result or missing_catalog(result)
            entry['recheck_after'] = time.time() + (86400 if missing else 7 * 86400)
            if job.get('monitoring_policy_version'):
                entry['monitoring_policy_attempted'] = job['monitoring_policy_version']
            if job.get('covariance_policy_version'):
                attempts = entry.get('covariance_policy_attempts', 0) + 1
                entry['covariance_policy_attempts'] = attempts
                review = (result or {}).get('covariance_review', {})
                reviewed = review.get('version') == job['covariance_policy_version'] and review.get('state') == 'complete'
                if reviewed or attempts >= 3:
                    entry['covariance_policy_attempted'] = job['covariance_policy_version']
                else:
                    entry['covariance_retry_at'] = time.time() + min(86400, 3600 * 2**(attempts - 1))
            if result:
                entry.update(latest_recheck=job['id'], recheck_version=VERSION,
                             signals=summarize({'results': [result]}))
                if result.get('recheck', {}).get('policy_updated_ranks') or result.get('recheck', {}).get('covariance_updated'):
                    entry['watch_checked_at'] = 0  # Newly retained signals get the next bounded data check.
            atomic_json(entry_path, entry)
        ledger.mark_reconciled(job['id'])
        if state.get('active_job') == job['id']:
            state.update(active_job=None, message='Finding the next light curve')


def schedule(manager, state):
    from .survey import directory
    from .limits import CapacityError, RETRY_SECONDS
    from .manager import QueueFull
    from .retention import DetailsPending
    from .vetting_policy import needs_update, VERSION as POLICY_VERSION
    from .covariance.policy import needs_repair, VERSION as COVARIANCE_VERSION
    # At most one repair per minute, with the same process/storage/priority limits
    # as searches. Prefer unresolved signals over already-screened history.
    if state.get('next_recheck', 0) > time.time():
        return False
    entries = [(p,json.loads(p.read_text())) for p in ledger.entry_paths(SHARED_OWNER,due='recheck',limit=100)]
    entries.sort(key=lambda item: (not any(s.get('flux_status') == 'not_evaluated' for s in item[1].get('signals', [])),
                                   item[1].get('recheck_after', 0), item[1].get('completed_at', 0)))
    for path, entry in entries:
        ledger.defer_entry(path,'recheck',time.time()+86400)
        if entry.get('state') != 'complete' or ledger.jobs(parent=entry['job_id'],operation='recheck',state={'queued','running','paused'}):
            continue
        basis = entry.get('latest_recheck', entry['job_id'])
        folder = manager.directory(SHARED_OWNER, basis, restore=False)
        result_file = folder / f"result-{entry['tic']}.json"
        from .compression import result_bytes
        try:
            result = json.loads(result_bytes(folder, result_file.name))
        except FileNotFoundError:
            continue
        covariance_repair = (needs_repair(result) and entry.get('covariance_policy_attempted') != COVARIANCE_VERSION
                             and entry.get('covariance_retry_at', 0) <= time.time())
        policy_update = needs_update(result)
        first_policy_attempt = policy_update and entry.get('monitoring_policy_attempted', 0) < POLICY_VERSION
        if not first_policy_attempt and not covariance_repair and entry.get('recheck_after', 0) > time.time():
            continue
        checks = result.get('known', {}).get('checks', [])
        missing = missing_catalog(result)
        incomplete_flux = any(c.get('vetting', {}).get('status') == 'not_evaluated' for c in result.get('candidates', []))
        if (not policy_update and not covariance_repair and result.get('known', {}).get('lookup_version', 0) >= 2 and result.get('vetting_version', 0) >= 2
                and not entry.get('latest_recheck') and result.get('created_at', 0) > time.time() - 86400):
            continue
        # Results without retained photometry/catalog provenance are legacy
        # evidence, not automatically reinterpreted by this repair pass.
        from .retention import expired
        has_curves = any((folder / f"curve-{entry['tic']}{suffix}").exists() for suffix in ('.csv','.npz'))
        if not checks or (not has_curves and not expired(manager.read(SHARED_OWNER,basis))) or not (missing or incomplete_flux or policy_update or covariance_repair):
            continue
        parent = manager.read(SHARED_OWNER, entry['job_id'])
        request = {k: parent[k] for k in ('targets', 'sectors', 'source', 'period_min', 'period_max', 'trend_days', 'mask_known')}
        try:
            job = manager.create(SHARED_OWNER, {**request, 'survey': True, 'shared': True, 'operation': 'recheck',
                'parent_job': parent['id'], 'parent_key': path.stem, 'recheck_basis': basis,
                **({'covariance_policy_version': COVARIANCE_VERSION, 'covariance_only': True} if covariance_repair
                   else {'monitoring_policy_version': POLICY_VERSION})})
        except DetailsPending:
            # Keep the repair due after the local dependency has had time to
            # finish, without pausing fresh searches or another target's repair.
            ledger.defer_entry(path, 'recheck', time.time()+60)
            continue
        except CapacityError as exc:
            state.update(state='waiting', wait_reason='storage', message=str(exc), next_check=time.time() + RETRY_SECONDS)
            return True
        except QueueFull:
            return False  # a full queue schedules nothing; the repair stays due
        entry['recheck_after'] = time.time()+60
        atomic_json(path,entry)
        state.update(active_job=state.get('active_job') or job['id'], active_key=state.get('active_key') or path.stem, next_recheck=time.time() + 60,
                     message=f"Retrying saved checks for TIC {entry['tic']}")
        return True
    return False


def refresh_matches(result, directory=None):
    from .catalog_policy import period_matches
    from .cadence import read_table
    from .reports import photometry_lane, lane_data
    observed = {}
    for candidate in result['candidates']:
        lane = photometry_lane(candidate)
        key = (lane, candidate.get('covariance_review', {}).get('photometry_file'))
        if key not in observed:
            observed[key] = None
            if directory is not None:
                suffix = '-'+lane if lane in {'baseline','enhanced'} else ''
                try:
                    data = (lane_data(directory, result, candidate, None) if key[1] else
                            read_table(directory / f"curve-{result['tic']}{suffix}.npz"))
                    name = 'time_btjd' if 'time_btjd' in (data.dtype.names or ()) else 'time'
                    observed[key] = data[name]+2457000
                except (OSError,ValueError,KeyError,IndexError): pass
        epoch = candidate.get('epoch_bjd_tdb')
        if epoch is None and candidate.get('epoch_btjd') is not None: epoch = candidate['epoch_btjd']+2457000
        candidate['matches'] = period_matches(candidate['period_days'], result['known']['signals'],
            epoch_bjd=epoch,duration_days=(candidate.get('duration_hours') or 0)/24,observed_times=observed[key],
            period_error_days=candidate.get('period_error_days'),epoch_error_days=candidate.get('epoch_error_days'))
        flags = [f for f in candidate.get('flags', []) if f not in {
            'Period or harmonic matches a catalogued signal', 'Some known-object catalogs could not be checked'}]
        if candidate['matches']:
            flags.append('Period or harmonic matches a catalogued signal')
        if missing_catalog(result):
            flags.append('Some known-object catalogs could not be checked')
        candidate['flags'] = flags


def run(directory, request, progress):
    if request.get('covariance_only'):
        repair_covariance(directory, request, progress)
        return
    from .reports import build_reports, VETTING_VERSION
    from .vetting_policy import apply, POLICY
    target = request['targets'][0]
    result_path = directory / f'result-{target}.json'
    if not result_path.exists():
        parent = root() / 'shared' / 'jobs' / request['recheck_basis']
        from .compression import restore
        restore(parent)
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
        refresh_matches(result,parent)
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
        for pattern in ('curve-*.csv', 'curve-*.npz', 'heldout-*.csv', 'heldout-*.npz', '*.meta.json', 'prediction-*.json', 'source/**/*.py', 'search-source/**/*.py', 'followup-source/**/*.py', 'figure-*.png', 'source-reference.json', '*-source-reference.json'):
            for source in parent.glob(pattern):
                if rerun_flux and source.name.startswith('figure-') and '-joint-' not in source.name:
                    continue
                relative = source.relative_to(parent)
                if rerun_flux and relative.name == 'source-reference.json':
                    relative = Path('search-source-reference.json')
                if rerun_flux and relative.parts[0] == 'source':
                    relative = Path('search-source') / Path(*relative.parts[1:])
                dest = directory / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists():
                    os.link(source, dest)
        if rerun_flux:
            progress(35, 'Completing available light-curve tests', 'vetting')
            result.pop('report_error', None)
            result['figures'] = []
            for candidate in result['candidates']: candidate['figures'] = []
            build_reports(directory, result, render=False)
        for candidate in result['candidates']:
            apply(candidate.setdefault('vetting', {}))
        # build_reports also applies the policy when stellar inputs improve.
        updated_ranks = [c['rank'] for c in result['candidates'] if c['rank'] not in previous_policy_ranks
                         and any(check.get('policy') == POLICY for check in c['vetting'].get('checks', []))]
        from .evidence import snapshot_source
        provenance = {}
        snapshot_source(directory,provenance,folder='recheck-source')
        result['recheck'] = {'version': VERSION, 'checked_at': time.time(), 'original_search': request['parent_job'],
                             'basis': request['recheck_basis'], 'basis_sha256': hashlib.sha256(original.read_bytes()).hexdigest(),
                             'flux_recomputed': rerun_flux, 'stellar_lookup': stellar_status, **provenance,
                             'monitoring_policy': POLICY, 'policy_updated_ranks': updated_ranks,
                             'scope': 'Catalog and flux checks at the original detected periods; no new period search.'}
        atomic_json(directory / 'original-result.json', json.loads(original.read_text()))
        atomic_json(result_path, result)
    atomic_json(directory / 'outcome.json', {'state': 'complete', 'message': 'Saved checks updated', 'completed_at': time.time()})


def repair_covariance(directory, request, progress):
    """One recoverable reference review; preserve catalog/outage states."""
    from .process import inherit_evidence
    from .covariance.pipeline import apply_saved
    from .evidence import snapshot_source
    target = request['targets'][0]
    destination = directory / f'result-{target}.json'
    if not destination.exists():
        parent = inherit_evidence(directory, {**request, 'parent_job': request['recheck_basis']})
        original = parent / destination.name
        result = json.loads(original.read_text())
        original_ranks = {c['rank'] for c in result.get('candidates', [])}
        progress(10, 'Completing the frozen review on retained reference photons', 'recheck')
        apply_saved(directory, result, request)
        new_alerts = [c['rank'] for c in result.get('candidates', []) if c['rank'] not in original_ranks
                      and c.get('covariance_review', {}).get('alert') is True]
        if new_alerts:
            if result.get('followup'):
                result['followup_before_covariance_repair'] = result['followup']
            result['followup'] = {'status': 'pending', 'reason': 'New reference covariance hypotheses need their own follow-up.',
                                  'new_covariance_ranks': new_alerts}
        provenance = {}
        snapshot_source(directory, provenance, folder='recheck-source')
        result['recheck'] = {'version': VERSION, 'checked_at': time.time(), 'original_search': request['parent_job'],
                             'basis': request['recheck_basis'], 'basis_sha256': hashlib.sha256(original.read_bytes()).hexdigest(),
                             'flux_recomputed': False, 'stellar_lookup': 'not_requested',
                             'covariance_updated': result.get('covariance_review', {}).get('state') == 'complete',
                             'new_covariance_alert_ranks': new_alerts,
                             'scope': 'Previously omitted frozen reference-sector covariance search and review. Reuse retained photons or restore one original hash-pinned public exposure. Original catalog and flux checks retained; no supplemental BLS searches or new observations.',
                             **provenance}
        atomic_json(directory / 'original-result.json', json.loads(original.read_text()))
        atomic_json(destination, result)
    atomic_json(directory / 'outcome.json', {'state': 'complete', 'message': 'Retained reference review updated', 'completed_at': time.time()})
