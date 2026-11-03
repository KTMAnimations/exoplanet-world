"""Resumable enumeration of public TESS light curves, using the bounded job queue.

No target choices are required. The archive cursor and per-target/sector ledger
survive restarts. A survey never acquires telescope time or publishes results.
"""
from __future__ import annotations

import hashlib
import json
import time
import os
import shutil
import tempfile
from pathlib import Path
from uuid import UUID, uuid5

from .manager import DiscoveryManager, SHARED_OWNER, storage_available
from . import ledger
from .limits import CapacityError, check_capacity, RETRY_SECONDS
from .catalog_policy import consensus, followup_eligible

from .archive import ArchiveError, atomic_json, observations, root, valid_light_curve, released_sectors, star_details


SURVEY_SOURCES = ("SPOC", "TESS-SPOC", "QLP")
RESULT_GROUPS = ("shortlist", "incomplete", "screened", "reported")
PRESENCE_SECONDS = 45


def prefetch_stellar_batch(manager, targets, state):
    """One bounded TIC batch per new manifest page; cached rows serve workers too."""
    ids = list(dict.fromkeys(str(target['tic']) for target in targets))[:100]
    if not ids or manager.stopping.is_set(): return {}
    if state.get('stellar_retry_at',0) > time.time():
        return {'stellar_prefetch':{'status':'backoff','retry_at':state['stellar_retry_at']}}
    try:
        stars = star_details(ids)
        return {'stellar_retry_at':0,'stellar_prefetch':{'status':'checked','requested':len(ids),
                'cached_or_fetched':len(stars),'checked_at':time.time()}}
    except (ArchiveError,OSError,ValueError,KeyError,TypeError) as exc:
        retry = time.time()+1800
        return {'stellar_retry_at':retry,'stellar_prefetch':{'status':'unavailable','requested':len(ids),
                'reason':str(exc),'retry_at':retry}}


def signal_group(signal):
    review = signal.get("review", {}).get("disposition", "unreviewed")
    if review == "follow-up":
        return "shortlist"
    if review == "rejected":
        return "screened"
    if review == "known" or (signal["status"] == "known" and not signal.get('followup_eligible')):
        return "reported"
    if signal.get('catalog_class') == 'binary':
        return "reported"
    if signal.get('catalog_class') == 'unresolved':
        return 'incomplete'
    if signal["status"] == "concern":
        return "screened"
    if signal.get("covariance_alert") and signal.get("catalog_status") == "checked":
        return "shortlist"
    if signal.get("flux_status") == "clear" and signal.get("catalog_status") == "checked":
        return "shortlist"
    return "incomplete"


def catalog_status(result):
    checks = result.get("known", {}).get("checks", [])
    return "checked" if checks and all(c["status"] == "checked" for c in checks) else "incomplete"


def directory(owner):
    owner = str(UUID(str(owner)))
    return root() / "shared" if owner == SHARED_OWNER else root() / "surveys" / owner


def initial():
    return {"state": "idle", "message": "Start the shared TESS survey.", "page": 1, "screened": 0, "errors": 0, "cycle": 1}


def shared_state():
    path = directory(SHARED_OWNER) / "survey.json"
    return json.loads(path.read_text()) if path.exists() else initial()


def legacy_enabled():
    """Preserve the old effective switch once, without reviving expired leases."""
    cutoff = time.time() - PRESENCE_SECONDS
    for path in (root() / "surveys").glob("*/participation.json"):
        data = json.loads(path.read_text())
        if data.get("state") == "running" and (data.get("background") or any(seen > cutoff for seen in data.get("clients", {}).values())):
            return True
    return False


def enabled():
    state = shared_state()
    return bool(state["enabled"]) if "enabled" in state else legacy_enabled()


def initialize_control():
    """Called under manager.lock before the worker starts or an explicit action."""
    state = shared_state()
    if "enabled" not in state:
        state["enabled"] = legacy_enabled()
        if state["enabled"] and state["state"] == "idle":
            state.update(state="running", message="Finding public light curves")
        atomic_json(directory(SHARED_OWNER) / "survey.json", state)
    return state


def read(owner):
    state = shared_state()
    running = bool(state["enabled"]) if "enabled" in state else legacy_enabled()
    state["enabled"] = running
    if state["state"] in {"running", "waiting"} and not running:
        state.update(state="paused", message="Paused")
    if str(owner) == SHARED_OWNER:
        return state
    # Compatibility for already-open clients; these now reflect the server switch.
    return {**state, "shared": True, "participating": running,
            "participation": "running" if running else "idle" if state["state"] == "idle" else "paused", "background": True}


def read_entry(path, owner=None):
    entry = json.loads(path.read_text())
    shared = path.parent.parent == directory(SHARED_OWNER)
    job_path = (root() / "shared" / "jobs" if shared else root() / "jobs" / path.parent.parent.name) / entry.get("job_id", "")
    if any("catalog_status" not in s or 'followup_eligible' not in s for s in entry.get("signals", [])):
        result_path = job_path / f"result-{entry.get('tic', '')}.json"
        from .compression import result_bytes
        try:
            result = json.loads(result_bytes(job_path, result_path.name))
        except FileNotFoundError:
            result = {}
        for signal in entry["signals"]:
            signal.setdefault("catalog_status", catalog_status(result))
            candidate = next((c for c in result.get('candidates', []) if c['rank'] == signal.get('rank')), None)
            if candidate:
                signal.update(**catalog_signal(entry.get('tic'), candidate))
    if shared:
        job_file = job_path / "job.json"
        saved = DiscoveryManager().assessment(owner, json.loads(job_file.read_text())) if owner and job_file.exists() else {}
        for signal in entry.get("signals", []):
            signal["review"] = saved.get(f"{signal['tic']}:{signal['rank']}", {})
    for signal in entry.get("signals", []):
        signal["group"] = signal_group(signal)
    entry["shared"] = shared
    return entry


_entries_reclassified = False


def catalog_signal(tic, candidate):
    """A survey signal's cached catalog class and follow-up eligibility, with the binary catalogs."""
    from .hunt import catalogued_binary
    binary = catalogued_binary(tic, candidate.get('period_days'))
    return {'catalog_class': consensus(candidate, binary)[0], 'followup_eligible': followup_eligible(candidate, binary)}


def reclassify_entries(manager, deadline):
    """Recompute the cached catalog classes of entries an earlier policy could have judged
    otherwise: unresolved signals, and stars in the binary catalogs. Once per entry;
    atomic_json reindexes each rewritten entry."""
    global _entries_reclassified
    from .catalog_policy import CLASS_VERSION
    from .compression import result_bytes
    if _entries_reclassified:
        return
    from .hunt import catalogued_binary
    with ledger.connection() as db:
        rows = db.execute("SELECT path, tic, payload LIKE '%unresolved%' FROM entries WHERE payload NOT LIKE ?", (f'%{CLASS_VERSION}%',)).fetchall()
    paths = [Path(path) for path, tic, unresolved in rows if unresolved or catalogued_binary(tic)]
    for path in paths:
        if time.monotonic() >= deadline or manager.stopping.is_set():
            return
        try:
            entry = json.loads(path.read_text())
            shared = path.parent.parent == directory(SHARED_OWNER)
            job_path = (root() / "shared" / "jobs" if shared else root() / "jobs" / path.parent.parent.name) / entry.get('latest_recheck', entry.get('job_id', ''))
            result = json.loads(result_bytes(job_path, f"result-{entry.get('tic', '')}.json"))
        except (OSError, ValueError):
            result = {}
        candidates = {c['rank']: c for c in result.get('candidates', [])}
        with manager.lock:
            try:
                entry = json.loads(path.read_text())
            except FileNotFoundError:
                continue
            for signal in entry.get('signals', []):
                candidate = candidates.get(signal.get('rank'))
                if candidate:
                    signal.update(**catalog_signal(entry.get('tic'), candidate))
            entry['catalog_version'] = CLASS_VERSION
            atomic_json(path, entry)
    _entries_reclassified = True


def entries(owner):
    paths = ledger.entry_paths(SHARED_OWNER)
    shared_ids = {json.loads(path.read_text()).get('job_id') for path in paths}
    if str(owner) != SHARED_OWNER:
        paths += [path for path in ledger.entry_paths(owner)
                  if reused_id(json.loads(path.read_text()).get('job_id')) not in shared_ids]
    return [read_entry(path, owner) for path in sorted(paths, key=lambda p:p.stat().st_mtime, reverse=True)]


def status(owner, page=1, view="all"):
    state = read(owner)
    summary = ledger.entry_page(owner, page, view, readonly=True)
    rows = [read_entry(path, owner) for path in summary.pop('paths')]
    if view == 'pending':
        from .reported_signals import catalog_index, snapshot
        index = catalog_index(snapshot())
        # An entry can contain both a known period and a distinct new signal.
        # Filter its signals as well as its page identity and global count.
        for entry in rows:
            entry['signals'] = [signal for signal in entry.get('signals', [])
                if signal_group(signal) == 'shortlist' and signal.get('review', {}).get('disposition', 'unreviewed') == 'unreviewed'
                and index.checked(entry['tic']) and not index.period_association(entry['tic'], signal.get('period_days'))]
    state['screened'] = summary.pop('screened')
    summary['incomplete_searches'] = summary.pop('incomplete')
    return {**{k: v for k,v in state.items() if k not in {'pending','seen_page'}}, **summary,
            'entries': rows, 'results_page': page, 'has_more': summary['matching'] > page*30}


def activity(manager, state):
    job = state.get("active_search")
    if job and job["state"] in {"queued", "running", "paused"}:
        if state.get("shared") and state["state"] in {"idle", "paused"}:
            execution = "pausing" if job["state"] == "running" else "inactive"
        else:
            execution = "waiting_for_storage" if job.get("pause_reason") == "storage" else "waiting_for_observations" if manager.blocked_by_observations or job.get("pause_reason") == "observations" else "inactive" if job.get("pause_reason") == "inactive" else "queued" if job["state"] == "queued" else "processing"
    elif job:
        execution = "saving"
    elif state.get("active_job"):
        execution = "unavailable"
    elif state["state"] in {"idle", "paused"}:
        execution = state["state"]
    elif manager.blocked_by_observations:
        execution = "waiting_for_observations"
    elif manager.current:
        execution = "queued"
    elif state["state"] == "waiting" and state.get("next_check", 0) > time.time():
        execution = "waiting"
    else:
        execution = "indexing"
    return {"state": execution, "pause_after_current": not state.get("shared") and state["state"] == "paused" and bool(job and job["state"] in {"queued", "running", "paused"})}


def control(manager, owner, action, client_id=None):
    with manager.lock:
        # Browser lifecycle requests from older tabs cannot change the server switch.
        if action in {"heartbeat", "leave"}:
            return {**status(owner), "client_active": False}
        if action not in {"start", "pause"}:
            raise ValueError("Unknown survey action")
        state = initialize_control()
        state.update(enabled=action == "start", updated_at=time.time())
        if action == "start":
            if state["state"] in {"idle", "paused"}:
                state.update(state="running", message="Finding public light curves", next_check=0)
                state.setdefault("created_at", time.time())
        else:
            state.update(state="paused", message="Paused")
        atomic_json(directory(SHARED_OWNER) / "survey.json", state)
        return {**status(owner), "client_active": False}


def entry_key(tic, sector):
    return hashlib.sha256(f"{tic}:{sector}".encode()).hexdigest()


def needs_review(signal):
    disposition = signal.get("review", {}).get("disposition", "unreviewed")
    return disposition == "follow-up" or (disposition == "unreviewed" and (signal.get('followup_eligible') or signal["status"] == "review"))


def sync_review(manager, owner, job):
    """Keep the review queue current without replacing automated assessments."""
    if not job.get("survey"):
        return
    path = directory(owner) / "entries" / f"{entry_key(job['targets'][0], job['sectors'][0])}.json"
    if path.exists():
        entry = json.loads(path.read_text())
        if entry["job_id"] == job["id"]:
            entry["signals"] = summarize(manager.status(owner, job["id"]))
            atomic_json(path, entry)


def summarize(job):
    from .timing_refinement import review_groups
    results = []
    for result in job.get("results", []):
        for _origin, candidate, group in review_groups(result.get("candidates", [])):
            vet = candidate.get("vetting", {})
            saved = [job.get('saved', {}).get(f"{result['tic']}:{c['rank']:g}")
                     or job.get('saved', {}).get(f"{result['tic']}:{c['rank']}") for c in group]
            review = max((s for s in saved if s), key=lambda s: s.get('updated_at', 0), default={})
            covariance = candidate.get("covariance_review", {})
            catalogued = catalog_signal(result['tic'], candidate)
            if candidate.get("matches") or catalogued['catalog_class'] == 'binary':
                state = "known"
            elif covariance:
                state = "review" if covariance.get("alert") else "concern"
            else:
                state = "concern" if vet.get("status") == "concern" else "review"
            reason = ("Catalogued eclipsing binary" if catalogued['catalog_class'] == 'binary'
                      else "Catalog period or harmonic match" if state == "known"
                      else "Covariance score unavailable; original flux checks retained" if covariance and covariance.get('score') is None
                      else "Frozen covariance review score passed" if covariance and covariance.get("alert")
                      else "Frozen covariance review score did not pass" if covariance
                      else next((c["description"] for c in vet.get("checks", []) if c["status"] == "concern"),
                                next((c["description"] for c in vet.get("checks", []) if c["status"] == "needs_data"),
                                     "Source verification needed" if vet.get("status") == "clear" else "Flux checks incomplete")))
            results.append({"tic": result["tic"], "rank": candidate["rank"], "period_days": candidate["period_days"],
                            **catalogued,
                            "depth_ppm": candidate["depth_ppm"], "transits": candidate["transits"], "status": state,
                            "catalog_status": catalog_status(result),
                            "flux_status": vet.get("status", "not_evaluated"), "review": review,
                            "covariance_alert": covariance.get("alert") if covariance else None,
                            "covariance_score": covariance.get("score") if covariance else None,
                            "reason": reason})
    return results


TRANSIENT_RETRIES = 3


def _retry_transient(manager, state, path):
    """A search that failed on a temporary archive or queue problem is queued again a
    day later, at most three times, rather than waiting for the next archive sweep.
    One per minute, so retries never crowd out new stars."""
    from .manager import QueueFull
    now = time.time()
    if state.get('next_transient_retry', 0) > now:
        return False
    entry_path = ledger.transient_failure(now - 86400, TRANSIENT_RETRIES)
    state['next_transient_retry'] = now + (60 if entry_path else 3600)
    try:
        entry = json.loads(entry_path.read_text()) if entry_path else None
        failed = entry and manager.read(SHARED_OWNER, entry['job_id'])
    except (OSError, ValueError, KeyError):
        failed = None
    if not failed:
        atomic_json(path, state)
        return False
    attempts = entry.get('transient_retries', 0) + 1
    request = {key: failed[key] for key in ('targets', 'sectors', 'source', 'period_min', 'period_max', 'trend_days',
                                            'mask_known', 'products', 'cohort') if key in failed}
    try:
        job = manager.create(SHARED_OWNER, {**request, 'survey': True, 'shared': True, 'transient_retries': attempts})
    except (QueueFull, ArchiveError, ValueError):
        atomic_json(path, state)
        return False
    atomic_json(entry_path, {**entry, 'transient_retries': attempts, 'retry_after': now + 86400})
    state.update(active_job=state.get('active_job') or job['id'], state='running',
                 message=f"Retrying TIC {entry['tic']} · sector {entry['sector']}")
    atomic_json(path, state)
    return True


def _queue_pending(manager, state, path):
    """Consume cached targets under manager.lock; never enumerate the archive."""
    pending = state.get('pending', [])
    removed = 0
    requests = [search_request(target) for target in pending]
    complete = ledger.completed_keys([ledger.request_key(request) for request in requests]) | ledger.covered_requests(requests)
    while pending:
        target, request = pending[0], requests[0]
        key = entry_key(target['tic'],target['sector'])
        previous_path = path.parent / 'entries' / f'{key}.json'
        previous = json.loads(previous_path.read_text()) if previous_path.exists() else {}
        duplicate = ledger.request_key(request) in complete
        # Compatibility for saved queues without product/version metadata.
        legacy_duplicate = not target.get('products') and previous.get('state') == 'complete'
        recent_failure = previous.get('state') != 'complete' and previous.get('completed_at',0) > time.time()-86400 and (previous.get('request_key') == ledger.request_key(request) or not target.get('products'))
        if not (duplicate or legacy_duplicate or recent_failure): break
        pending, requests = pending[1:], requests[1:]
        removed += 1
    if removed:
        state.update(pending=pending, duplicates_skipped=state.get('duplicates_skipped',0)+removed)
        atomic_json(path,state)
    if pending:
        active_hosts = {str(target) for row in ledger.jobs(shared=True,operation='search',state={'queued','running','paused'}) for target in row['data'].get('targets',[])}
        available = next((i for i,target in enumerate(pending) if str(target['tic']) not in active_hosts),None)
        if available is None:
            state['pending']=pending
            atomic_json(path,state)
            return 'handled'
        if available:
            pending = pending[available:]+pending[:available]
            requests = requests[available:]+requests[:available]
        target, request = pending[0], requests[0]
        key = entry_key(target['tic'], target['sector'])
        if manager.stopping.is_set() or not enabled():
            return 'handled'
        try:
            job = manager.create(SHARED_OWNER,request)
        except (ArchiveError,ValueError) as exc:
            state.update(state='waiting',message=str(exc),next_check=time.time()+RETRY_SECONDS,wait_reason='storage' if isinstance(exc,CapacityError) else 'retry')
            atomic_json(path,state)
            return 'handled'
        state.update(active_job=state.get('active_job') or job['id'], active_key=state.get('active_key') if state.get('active_job') else key,
                     pending=pending[1:],state='running',message=f"Screening TIC {target['tic']} · sector {target['sector']}")
        atomic_json(path,state)
        return 'queued'
    return 'handled' if removed else None


def _wake_storage(state, path):
    """Only storage deadlines may end early, using indexed bytes without a scan."""
    if state.get('wait_reason') == 'storage' and state.get('next_check', 0) > time.time() and storage_available():
        state.update(next_check=0)
        state.pop('wait_reason', None)
        atomic_json(path, state)


def refill_cached(manager):
    """Fill remote headroom from cached targets even while monitoring awaits HTTP.

    This path never advances the archive cursor or performs reconciliation/network
    work. Each admission rereads shared state under the same lock as inventory
    publication, so it cannot overwrite a newly enumerated page or a pause.
    """
    from .remote import capacity
    from .manager import local_search_count
    manager.wake_storage_waiters()
    queued = 0
    for _ in range(32):
        with manager.lock:
            if manager.stopping.is_set() or not enabled() or not getattr(manager, '_legacy_reused', False):
                break
            slots = capacity()
            if not slots or local_search_count() >= slots * 2:
                break
            if ledger.job_count(active=True) >= max(12, (manager.worker_count + slots) * 4):
                break
            path = directory(SHARED_OWNER) / 'survey.json'
            state = read(SHARED_OWNER)
            if state['state'] not in {'running', 'waiting'} or not state.get('pending'):
                break
            _wake_storage(state, path)
            if state.get('next_check', 0) > time.time():
                break
            try:
                check_capacity()
            except CapacityError as exc:
                state.update(state='waiting', message=str(exc), next_check=time.time()+RETRY_SECONDS, wait_reason='storage')
                atomic_json(path, state)
                break
            state.pop('wait_reason', None)
            if _queue_pending(manager, state, path) != 'queued':
                break
            queued += 1
    return queued


def advance(manager):
    """One scheduling step, only called when the discovery subprocess is idle.

    Network enumeration is outside manager.lock so pause/status remain responsive.
    The control state is re-read before committing work to honor a concurrent pause.
    """
    with manager.lock:
        if manager.stopping.is_set(): return
        if enabled() and not getattr(manager, "_legacy_reused", False):
            reuse_legacy(manager)
            manager._legacy_reused = True
        if not (directory(SHARED_OWNER) / "survey.json").exists():
            if not enabled():
                return
            atomic_json(directory(SHARED_OWNER) / "survey.json", {**initial(), "state": "running"})
    for path in [directory(SHARED_OWNER) / "survey.json"]:
        owner = SHARED_OWNER
        with manager.lock:
            state = read(owner)
            from .background_followup import reconcile, schedule
            from . import recheck
            previous_state = dict(state)
            reconcile(manager, state)
            recheck.reconcile(manager, state)
            if state != previous_state:
                atomic_json(path, state)
            search_rows = ledger.jobs(shared=True, operation='search', pending_reconcile=True)
            for item in search_rows:
                if item['state'] in {'queued','running','paused'}:
                    continue
                if item['data'].get('cache_rebuild_of'):
                    ledger.mark_reconciled(item['id'])
                    continue
                job = manager.status(owner, item['id'])
                key = entry_key(job['targets'][0],job['sectors'][0])
                signals = summarize(job)
                row = {'tic': job['targets'][0], 'sector': job['sectors'][0], 'job_id': job['id'], 'state': job['state'],
                       'signals': signals, 'message': job['message'], 'completed_at': job.get('completed_at',time.time()), 'errors': job.get('errors',{}),
                       'request_key': job.get('request_key'), 'science_version': job.get('science_version'),
                       **({'transient_retries': job['transient_retries']} if job.get('transient_retries') else {}),
                       'policy': 'tess-survey-2', 'scope': 'Versioned host search; combined available sectors and calibrated duration/period coverage.'}
                atomic_json(path.parent / 'entries' / f'{key}.json',row)
                manager.completed_stages(manager.read(owner,job['id']))
                ledger.mark_reconciled(job['id'])
            manager.wake_storage_waiters()
            active = ledger.jobs(shared=True,state={'queued','running','paused'})
            state['active_jobs'] = [row['id'] for row in active]
            state['active_job'] = active[0]['id'] if active else None
            if active:
                first = active[0]['data']
                state['active_key'] = first.get('parent_key') or entry_key(first['targets'][0],first['sectors'][0])
            atomic_json(path,state)
            if not enabled() or state["state"] not in {"running", "waiting"}:
                continue
            _wake_storage(state, path)
            if state.get("next_check", 0) > time.time() and state.get("wait_reason") in {"storage", "retry"}:
                continue
            # A small ready backlog keeps every numerical worker busy.
            from .remote import capacity
            from .manager import local_search_count
            remote_slots = capacity()
            refill_local = bool(remote_slots and local_search_count() < remote_slots * 2)
            queued = ledger.job_count(active=True)
            if queued >= max(12, (manager.worker_count + remote_slots) * 4):
                continue
            # The places manager.create keeps for new stars when no computer is connected.
            reserve = not remote_slots and ledger.fresh_search_count() < manager.worker_count
            try:
                check_capacity()
            except CapacityError as exc:
                state.update(state="waiting", message=str(exc), next_check=time.time() + RETRY_SECONDS, wait_reason="storage")
                atomic_json(path, state)
                return
            state.pop("wait_reason", None)
            turn = state.get('schedule_turn',0)
            state['schedule_turn'] = turn+1
            if not refill_local and (((turn % 3 == 1 or not state.get('pending')) and schedule(manager,state)) or ((turn % 3 == 2 or not state.get('pending')) and recheck.schedule(manager,state))):
                atomic_json(path,state)
                return
            # Waiting local-only detail rebuilds must not veto the bounded
            # server review/follow-up slots. The hard queue/storage limits above
            # still apply; the smaller backlog limit throttles fresh searches.
            if queued >= max(4, (manager.worker_count + remote_slots) * 2) and not refill_local and not reserve:
                atomic_json(path, state)  # Advance the fair turn even while searches wait.
                continue
            if _retry_transient(manager, state, path):
                return
            if state.get("next_check", 0) > time.time():
                if state.get('message') != 'Archive sweep complete. Checking for new sectors daily.':
                    state.update(state='waiting', message='Archive sweep complete. Checking for new sectors daily.')
                    atomic_json(path, state)
                continue
            if _queue_pending(manager, state, path):
                return
            if state.pop("wait_after_page", False):
                state.pop("sector_inventory", None)
                state.update(state="waiting", next_check=time.time() + 86400, message="Archive sweep complete. Checking for new sectors daily.")
                atomic_json(path, state)
                return
            page = state.get("page", 1)
        try:
            inventory = state.get("sector_inventory") or released_sectors()
            sector_index, source_index = state.get("sector_index", 0), state.get("source_index", 0)
            sector = inventory["sectors"][sector_index]
            source = SURVEY_SOURCES[source_index]
            payload = observations(sector=sector, source=source, page=page, size=500)
            with manager.lock:
                if manager.stopping.is_set(): return
                ledger.index_products(payload["data"])
                apply_manifest(payload["data"])
            targets = {}
            for row in payload["data"]:
                if valid_light_curve(row):
                    tic, sector = str(int(row["target_name"])), int(row["sequence_number"])
                    if 1 <= sector <= 999:
                        targets.setdefault((tic,sector), {"tic":tic,"sector":sector,"products":[]})["products"].append(row)
            pages = int(payload.get("paging", {}).get("pagesFiltered", page))
            with manager.lock:
                if manager.stopping.is_set() or not enabled(): return
                stellar_state = read(owner)
            stellar_update = prefetch_stellar_batch(manager,list(targets.values()),stellar_state)
            with manager.lock:
                current = read(owner)
                if manager.stopping.is_set() or not enabled() or current["state"] not in {"running", "waiting"}:
                    return
                current.update(pending=ledger.prioritize_targets(ledger.preferred_manifest_targets(list(targets.values()))), page=page + 1, archive_pages=pages, last_check=time.time(), state="running", **stellar_update,
                               sector_inventory=inventory, current_sector=sector, current_source=source,
                               message=f"Indexing sector {sector} · {source}")
                if page >= pages:
                    source_index += 1
                    if source_index >= len(SURVEY_SOURCES):
                        source_index = 0
                        sector_index += 1
                    current.update(page=1, source_index=source_index, sector_index=sector_index)
                    if sector_index >= len(inventory["sectors"]):
                        current.update(sector_index=0, source_index=0, cycle=current.get("cycle", 1) + 1, wait_after_page=True)
                atomic_json(path, current)
        except (ArchiveError, ValueError, KeyError, TypeError) as exc:
            with manager.lock:
                if manager.stopping.is_set(): return
                current = read(owner)
                if current["state"] in {"running", "waiting"}:
                    current.update(state="waiting", next_check=time.time() + 300, message=f"Archive unavailable; retrying in five minutes. {exc}", wait_reason="retry")
                    atomic_json(path, current)
        return


def watch_new_data(manager):
    """Check one unresolved star per minute, at most daily per saved result.

    This runs independently of the full-archive sweep. A new sector is flagged;
    it is not presented as an independent confirmation without measurement.
    """
    now = time.time()
    if not enabled() or getattr(manager, '_next_discovery_watch', 0) > now:
        return
    manager._next_discovery_watch = now + 60
    try:
        check_capacity(reserve=0)
    except CapacityError:
        return
    paths = [directory(SHARED_OWNER) / 'survey.json', *(p / 'survey.json' for p in (root() / 'surveys').glob('*') if p.is_dir())]
    for path in paths:
        owner = SHARED_OWNER if path.parent == directory(SHARED_OWNER) else path.parent.name
        with manager.lock:
            if not enabled():
                return
            entries = ledger.entry_paths(owner, due='watch', limit=50)
            chosen = None
            for entry_path in entries:
                entry = read_entry(entry_path)
                if owner != SHARED_OWNER and (directory(SHARED_OWNER) / 'jobs' / reused_id(entry['job_id']) / 'job.json').exists():
                    continue
                if any(needs_review(s) for s in entry['signals']) and entry.get('watch_checked_at', entry['completed_at']) < now - 86400:
                    chosen = (entry_path, entry)
                    break
            if not chosen:
                continue
        entry_path, entry = chosen
        try:
            payload = observations(entry['tic'], source='auto', size=500)
            if int(payload.get('paging', {}).get('pagesFiltered', 1)) > 1:
                raise ArchiveError('Coverage listing is incomplete')
            sectors = sorted({int(r['sequence_number']) for r in payload['data'] if valid_light_curve(r)})
            job = manager.status(owner, entry['job_id'])
            known = {entry['sector']}
            known.update(sector for item in entry.get('followups', []) for sector in item.get('measured_sectors', []))
            for result in job.get('results', []):
                known.update(item['sector'] for item in result.get('followup', {}).get('sectors', []))
            entry.update(new_sectors=[s for s in sectors if s not in known], watch_status='checked', watch_checked_at=now)
        except (ArchiveError, ValueError, FileNotFoundError):
            entry.update(watch_status='unavailable', watch_checked_at=now)
        with manager.lock:
            if not manager.stopping.is_set() and entry_path.exists():
                current = json.loads(entry_path.read_text())
                if current['job_id'] == entry['job_id']:
                    # A reviewer may have saved an assessment during the request.
                    current.update({k: entry[k] for k in ('new_sectors', 'watch_status', 'watch_checked_at') if k in entry})
                    atomic_json(entry_path, current)
        return


def reused_id(job_id):
    return str(uuid5(UUID(SHARED_OWNER), str(job_id)))


def reuse_legacy(manager):
    """Reuse completed survey evidence; leave all original files and private notes intact.

    Only completed automatic searches with the survey configuration qualify. Manual
    searches stay private. Publish a sanitized snapshot atomically before its ledger.
    This also recovers a snapshot published just before a server restart.
    """
    for source in (root() / "jobs").glob("*/*/job.json"):
        old = json.loads(source.read_text())
        if old.get('extended_search') or not old.get("survey") or old["state"] != "complete" or len(old["targets"]) != 1 or len(old["sectors"]) != 1:
            continue
        expected = {"source": "auto", "period_min": .5, "period_max": 15, "trend_days": 2, "mask_known": False}
        if any(old.get(k) != v for k, v in expected.items()):
            continue
        tic, sector = old["targets"][0], old["sectors"][0]
        key = entry_key(tic, sector)
        entry_path = directory(SHARED_OWNER) / "entries" / f"{key}.json"
        if entry_path.exists():
            continue
        from .compression import restore
        restore(source.parent)
        if not (source.parent / f"result-{tic}.json").exists() or not (source.parent / f"curve-{tic}.csv").exists():
            continue
        job_id = reused_id(old["id"])
        destination = manager.directory(SHARED_OWNER, job_id)
        if not (destination / "job.json").exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".reuse-", dir=destination.parent))
            try:
                for pattern in ("result-*.json", "curve-*.csv", "curve-*.npz", "*.meta.json", "figure-*.png", "heldout-*.csv", "heldout-*.npz", "prediction-*.json", "source-reference.json", "*-source-reference.json"):
                    for evidence in source.parent.glob(pattern):
                        # Completed evidence is immutable. Hard links avoid copying GBs;
                        # deleting a private job cannot delete the shared snapshot.
                        os.link(evidence, staging / evidence.name)
                if (source.parent / "source").exists():
                    shutil.copytree(source.parent / "source", staging / "source", copy_function=os.link)
                job = {**expected, "id": job_id, "owner": SHARED_OWNER, "targets": [tic], "sectors": [sector],
                       "state": "complete", "message": old.get("message", "Search complete"), "progress": 100,
                       "created_at": old["created_at"], "saved": {}, "operation": "search", "attempts": 0,
                       "survey": True, "shared": True, "legacy_job": old["id"], "reused": True, "errors": old.get("errors", {})}
                atomic_json(staging / "job.json", job)
                os.rename(staging, destination)
                ledger.notify_json(destination / "job.json",job)
                ledger.sync_files(destination)
            finally:
                if staging.exists():
                    shutil.rmtree(staging)
        private_review = manager.reviews(source.parent.parent.name, job_id)
        if old.get("saved") and not private_review.exists():
            atomic_json(private_review, old["saved"])
        job = manager.status(SHARED_OWNER, job_id)
        atomic_json(entry_path, {"tic": tic, "sector": sector, "job_id": job_id, "state": "complete",
                                "signals": summarize(job), "message": job["message"], "completed_at": job["created_at"],
                                "policy": "tess-survey-1", "reused": True, "errors": job.get("errors", {})})
        state = shared_state()
        state["screened"] = state.get("screened", 0) + 1
        # Preserve the server switch while reusing completed legacy evidence.
        if state["state"] == "idle" and enabled():
            state.update(state="running", message="Finding the next light curve")
        atomic_json(directory(SHARED_OWNER) / "survey.json", state)


def search_request(target):
    from .archive import select_manifest_products
    request = {'targets':[target['tic']], 'sectors':[target['sector']], 'source':'auto',
               'period_min':.5, 'period_max':15, 'trend_days':2, 'mask_known':False, 'survey':True, 'shared':True}
    if target.get('cohort'): request['cohort'] = target['cohort']
    if target.get('products'):
        request['products'] = select_manifest_products(target['products'],target['tic'],[target['sector']])
    return request


def apply_manifest(rows):
    """Join a fetched sector manifest to every monitored star, with no per-star HTTP."""
    by_tic = {}
    for row in rows:
        if valid_light_curve(row):
            by_tic.setdefault(str(int(row['target_name'])),set()).add(int(row['sequence_number']))
    with ledger.connection() as db:
        paths = []
        for tic,sectors in by_tic.items():
            paths.extend((Path(row['path']),sectors) for row in db.execute('SELECT path FROM entries WHERE tic=? AND monitoring=1',(tic,)))
    for path,sectors in paths:
        entry = json.loads(path.read_text())
        known = {entry['sector']} | {sector for item in entry.get('followups',[]) for sector in item.get('measured_sectors',[])}
        additions = sectors-known
        if additions:
            entry['new_sectors'] = sorted(set(entry.get('new_sectors',[])) | additions)
            entry.update(watch_status='manifest',watch_checked_at=time.time())
            atomic_json(path,entry)
