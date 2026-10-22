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

from .manager import DiscoveryManager, SHARED_OWNER
from .limits import CapacityError, check_capacity, RETRY_SECONDS
from .catalog_policy import catalog_class, followup_eligible

from .archive import ArchiveError, atomic_json, observations, root, valid_light_curve, released_sectors


SURVEY_SOURCES = ("SPOC", "TESS-SPOC", "QLP")
RESULT_GROUPS = ("shortlist", "incomplete", "screened", "reported")
PRESENCE_SECONDS = 45


def signal_group(signal):
    review = signal.get("review", {}).get("disposition", "unreviewed")
    if review == "follow-up":
        return "shortlist"
    if review == "rejected":
        return "screened"
    if review == "known" or (signal["status"] == "known" and not signal.get('followup_eligible')):
        return "reported"
    if signal.get('catalog_class') == 'unresolved':
        return 'incomplete'
    if signal["status"] == "concern":
        return "screened"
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


def presence(owner):
    path = directory(owner) / "participation.json"
    return json.loads(path.read_text()) if path.exists() else {"state": "idle", "clients": {}}


def live_clients(data):
    cutoff = time.time() - PRESENCE_SECONDS
    return {client: seen for client, seen in data.get("clients", {}).items() if seen > cutoff}


def participation(owner):
    data = presence(owner)
    return "running" if data["state"] == "running" and (data.get("background") or live_clients(data)) else "paused" if data["state"] != "idle" else "idle"


def enabled():
    return any(participation(p.name) == "running" for p in (root() / "surveys").iterdir() if p.is_dir()) if (root() / "surveys").exists() else False


def read(owner):
    state = shared_state()
    if state["state"] in {"running", "waiting"} and not enabled():
        state.update(state="paused", message="Paused")
    if str(owner) == SHARED_OWNER:
        return state
    personal = participation(owner)
    return {**state, "shared": True, "participating": personal == "running", "participation": personal, "background": bool(presence(owner).get("background"))}


def read_entry(path, owner=None):
    entry = json.loads(path.read_text())
    shared = path.parent.parent == directory(SHARED_OWNER)
    job_path = (root() / "shared" / "jobs" if shared else root() / "jobs" / path.parent.parent.name) / entry.get("job_id", "")
    if any("catalog_status" not in s or 'followup_eligible' not in s for s in entry.get("signals", [])):
        result_path = job_path / f"result-{entry.get('tic', '')}.json"
        result = json.loads(result_path.read_text()) if result_path.exists() else {}
        for signal in entry["signals"]:
            signal.setdefault("catalog_status", catalog_status(result))
            candidate = next((c for c in result.get('candidates', []) if c['rank'] == signal.get('rank')), None)
            if candidate:
                signal.update(catalog_class=catalog_class(candidate.get('matches', [])), followup_eligible=followup_eligible(candidate))
    if shared:
        job_file = job_path / "job.json"
        saved = DiscoveryManager().assessment(owner, json.loads(job_file.read_text())) if owner and job_file.exists() else {}
        for signal in entry.get("signals", []):
            signal["review"] = saved.get(f"{signal['tic']}:{signal['rank']}", {})
    for signal in entry.get("signals", []):
        signal["group"] = signal_group(signal)
    entry["shared"] = shared
    return entry


def entries(owner):
    shared = list((directory(SHARED_OWNER) / "entries").glob("*.json"))
    shared_ids = {json.loads(p.read_text())["job_id"] for p in shared}
    paths = list(shared)
    for path in ([] if str(owner) == SHARED_OWNER else (directory(owner) / "entries").glob("*.json")):
        entry = json.loads(path.read_text())
        # The exact same evidence is shown once; assessments are inherited privately.
        if entry.get("job_id") and reused_id(entry["job_id"]) in shared_ids:
            continue
        paths.append(path)
    return [read_entry(p, owner) for p in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)]


def status(owner, page=1, view="all"):
    state = read(owner)
    matching = []
    counts = dict.fromkeys(RESULT_GROUPS, 0)
    incomplete_searches = 0
    monitoring_count = 0
    all_entries = entries(owner)
    state["screened"] = sum(e.get("shared") and e.get("state") == "complete" for e in all_entries)
    for entry in all_entries:
        monitoring_count += sum(needs_review(s) for s in entry.get("signals", []))
        for signal in entry.get("signals", []):
            counts[signal["group"]] += 1
        incomplete_searches += entry.get("state") in {"failed", "cancelled"} or bool(entry.get("errors"))
        if view == "all" or (view == "review" and any(needs_review(s) for s in entry.get("signals", []))) or any(s["group"] == view for s in entry.get("signals", [])):
            matching.append(entry)
    rows = matching[(page - 1) * 30:page * 30]
    return {**{k: v for k, v in state.items() if k not in {"pending", "seen_page"}}, "entries": rows,
            "results_page": page, "has_more": len(matching) > page * 30, "total": len(all_entries), "matching": len(matching),
            "counts": counts, "monitoring_count": monitoring_count, "incomplete_searches": incomplete_searches}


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
        data = presence(owner)
        if action == "start":
            data.update(state="running", background=True, clients={}, updated_at=time.time())
        elif action == "pause":
            data.update(state="paused", clients={}, updated_at=time.time())
        elif not data.get("background"):
            # Older open tabs keep their lease behavior until explicitly started.
            clients = live_clients(data)
            client = str(UUID(str(client_id))) if client_id else None
            if action == "heartbeat" and client in clients and data["state"] == "running":
                clients[client] = time.time()
            elif action == "leave":
                clients.pop(client, None)
            data.update(state="running" if clients else "paused", clients=clients)
        else:
            # Stale blur/page-close requests must not stop an opted-in background run.
            return {"state": read(owner)["state"], "participating": data["state"] == "running", "client_active": False}
        atomic_json(directory(owner) / "participation.json", data)
        state = shared_state()
        if action == "start" and state["state"] in {"idle", "paused"}:
            state.update(state="running", message="Finding public light curves", next_check=0)
            state.setdefault("created_at", time.time())
        elif not enabled():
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
    results = []
    for result in job.get("results", []):
        for candidate in result.get("candidates", []):
            vet = candidate.get("vetting", {})
            state = "known" if candidate.get("matches") else "concern" if vet.get("status") == "concern" else "review"
            results.append({"tic": result["tic"], "rank": candidate["rank"], "period_days": candidate["period_days"],
                            "catalog_class": catalog_class(candidate.get('matches', [])), "followup_eligible": followup_eligible(candidate),
                            "depth_ppm": candidate["depth_ppm"], "transits": candidate["transits"], "status": state,
                            "catalog_status": catalog_status(result),
                            "flux_status": vet.get("status", "not_evaluated"), "review": job.get("saved", {}).get(f"{result['tic']}:{candidate['rank']}", {}),
                            "reason": "Catalog period or harmonic match" if state == "known" else next((c["description"] for c in vet.get("checks", []) if c["status"] == "concern"), "Source verification needed" if vet.get("status") == "clear" else "Flux checks incomplete")})
    return results


def advance(manager):
    """One scheduling step, only called when the discovery subprocess is idle.

    Network enumeration is outside manager.lock so pause/status remain responsive.
    The control state is re-read before committing work to honor a concurrent pause.
    """
    with manager.lock:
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
            active_id = state.get("active_job")
            if active_id:
                try:
                    job = manager.status(owner, active_id)
                except FileNotFoundError:
                    state.update(state="paused", message="A survey result was removed. Resume to continue.", active_job=None)
                    atomic_json(path, state)
                    return
                if job["state"] in {"queued", "running", "paused"}:
                    continue
                key = state["active_key"]
                signals = summarize(job)
                row = {"tic": job["targets"][0], "sector": job["sectors"][0], "job_id": job["id"], "state": job["state"],
                       "signals": signals, "message": job["message"], "completed_at": time.time(), "errors": job.get("errors", {}),
                       "policy": "tess-survey-1", "scope": "Single-sector periodic search; 0.5–15 days, limited to half the data baseline"}
                atomic_json(path.parent / "entries" / f"{key}.json", row)
                state["screened"] = state.get("screened", 0) + int(bool(job.get("results")))
                state["errors"] = state.get("errors", 0) + int(not bool(job.get("results")))
                state.update(active_job=None, message="Paused. Completed results are saved." if state["state"] == "paused" else "Finding the next light curve")
                atomic_json(path, state)
            if not enabled() or state["state"] not in {"running", "waiting"} or (state.get("next_check", 0) > time.time() and state.get("wait_reason") in {"storage", "retry"}):
                continue
            # Respect manual work and never create another active job for this owner.
            if any(j["state"] in {"queued", "running", "paused"} for j in manager.list(owner)):
                continue
            try:
                check_capacity()
            except CapacityError as exc:
                state.update(state="waiting", message=str(exc), next_check=time.time() + RETRY_SECONDS, wait_reason="storage")
                atomic_json(path, state)
                return
            state.pop("wait_reason", None)
            if schedule(manager, state):
                atomic_json(path, state)
                return
            if recheck.schedule(manager, state):
                atomic_json(path, state)
                return
            if state.get("next_check", 0) > time.time():
                if state.get('message') != 'Archive sweep complete. Checking for new sectors daily.':
                    state.update(state='waiting', message='Archive sweep complete. Checking for new sectors daily.')
                    atomic_json(path, state)
                continue
            pending = state.get("pending", [])
            if pending:
                target = pending[0]
                key = entry_key(target["tic"], target["sector"])
                previous_path = path.parent / "entries" / f"{key}.json"
                if previous_path.exists():
                    previous = json.loads(previous_path.read_text())
                    # Successful target/sector searches aren't repeated each cycle.
                    # Failed archive reads retry on the next daily sweep.
                    if previous["state"] == "complete" or previous.get("completed_at", 0) > time.time() - 86400:
                        state["pending"] = pending[1:]
                        atomic_json(path, state)
                        return
                try:
                    job = manager.create(owner, {"targets": [target["tic"]], "sectors": [target["sector"]], "source": "auto",
                        "period_min": .5, "period_max": 15, "trend_days": 2, "mask_known": False, "survey": True, "shared": True})
                except (ArchiveError, ValueError) as exc:
                    state.update(state="waiting", message=str(exc), next_check=time.time() + RETRY_SECONDS, wait_reason="storage" if isinstance(exc, CapacityError) else "retry")
                    atomic_json(path, state)
                    return
                state.update(active_job=job["id"], active_key=key, pending=pending[1:], state="running", message=f"Screening TIC {target['tic']} · sector {target['sector']}")
                atomic_json(path, state)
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
            payload = observations(sector=sector, source=source, page=page, size=100)
            targets = {}
            for row in payload["data"]:
                if valid_light_curve(row):
                    tic, sector = str(int(row["target_name"])), int(row["sequence_number"])
                    if 1 <= sector <= 999:
                        targets[(tic, sector)] = {"tic": tic, "sector": sector}
            pages = int(payload.get("paging", {}).get("pagesFiltered", page))
            with manager.lock:
                current = read(owner)
                if not enabled() or current["state"] not in {"running", "waiting"}:
                    return
                current.update(pending=list(targets.values()), page=page + 1, archive_pages=pages, last_check=time.time(), state="running",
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
            if (owner == SHARED_OWNER and not enabled()) or (owner != SHARED_OWNER and participation(owner) != 'running'):
                continue
            entries = sorted((path.parent / 'entries').glob('*.json'), key=lambda p: p.stat().st_mtime)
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
            if entry_path.exists():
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
        if not old.get("survey") or old["state"] != "complete" or len(old["targets"]) != 1 or len(old["sectors"]) != 1:
            continue
        expected = {"source": "auto", "period_min": .5, "period_max": 15, "trend_days": 2, "mask_known": False}
        if any(old.get(k) != v for k, v in expected.items()):
            continue
        tic, sector = old["targets"][0], old["sectors"][0]
        key = entry_key(tic, sector)
        entry_path = directory(SHARED_OWNER) / "entries" / f"{key}.json"
        if entry_path.exists():
            continue
        if not (source.parent / f"result-{tic}.json").exists() or not (source.parent / f"curve-{tic}.csv").exists():
            continue
        job_id = reused_id(old["id"])
        destination = manager.directory(SHARED_OWNER, job_id)
        if not (destination / "job.json").exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".reuse-", dir=destination.parent))
            try:
                for pattern in ("result-*.json", "curve-*.csv", "figure-*.png", "heldout-*.csv", "prediction-*.json"):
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
        # Legacy enabled surveys retain their participation without rewriting their cursor.
        if state["state"] == "idle" and enabled():
            state.update(state="running", message="Finding the next light curve")
        atomic_json(directory(SHARED_OWNER) / "survey.json", state)
