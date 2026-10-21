"""Resumable enumeration of public TESS light curves, using the bounded job queue.

No target choices are required. The archive cursor and per-target/sector ledger
survive restarts. A survey never acquires telescope time or publishes results.
"""
from __future__ import annotations

import hashlib
import json
import time
from uuid import UUID

from .archive import ArchiveError, atomic_json, observations, root, valid_light_curve, released_sectors


SURVEY_SOURCES = ("SPOC", "TESS-SPOC", "QLP")
RESULT_GROUPS = ("shortlist", "incomplete", "screened", "reported")


def signal_group(signal):
    review = signal.get("review", {}).get("disposition", "unreviewed")
    if review == "follow-up":
        return "shortlist"
    if review == "rejected":
        return "screened"
    if review == "known" or signal["status"] == "known":
        return "reported"
    if signal["status"] == "concern":
        return "screened"
    if signal.get("flux_status") == "clear" and signal.get("catalog_status") == "checked":
        return "shortlist"
    return "incomplete"


def catalog_status(result):
    checks = result.get("known", {}).get("checks", [])
    return "checked" if checks and all(c["status"] == "checked" for c in checks) else "incomplete"


def read_entry(path):
    entry = json.loads(path.read_text())
    # Enrich older ledgers for display without rewriting scientific results.
    if any("catalog_status" not in s for s in entry.get("signals", [])):
        result_path = root() / "jobs" / path.parent.parent.name / entry["job_id"] / f"result-{entry['tic']}.json"
        result = json.loads(result_path.read_text()) if result_path.exists() else {}
        for signal in entry["signals"]:
            signal.setdefault("catalog_status", catalog_status(result))
    for signal in entry.get("signals", []):
        signal["group"] = signal_group(signal)
    return entry


def directory(owner):
    return root() / "surveys" / str(UUID(str(owner)))


def read(owner):
    path = directory(owner) / "survey.json"
    if not path.exists():
        return {"state": "idle", "message": "Search public TESS light curves automatically.", "page": 1, "screened": 0, "errors": 0, "cycle": 1}
    return json.loads(path.read_text())


def status(owner, page=1, view="all"):
    state = read(owner)
    paths = sorted((directory(owner) / "entries").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    matching = []
    counts = dict.fromkeys(RESULT_GROUPS, 0)
    incomplete_searches = 0
    for path in paths:
        entry = read_entry(path)
        for signal in entry.get("signals", []):
            counts[signal["group"]] += 1
        incomplete_searches += entry.get("state") in {"failed", "cancelled"} or bool(entry.get("errors"))
        if view == "all" or (view == "review" and any(needs_review(s) for s in entry.get("signals", []))) or any(s["group"] == view for s in entry.get("signals", [])):
            matching.append(entry)
    rows = matching[(page - 1) * 30:page * 30]
    return {**{k: v for k, v in state.items() if k not in {"pending", "seen_page"}}, "entries": rows,
            "results_page": page, "has_more": len(matching) > page * 30, "total": len(paths), "matching": len(matching),
            "counts": counts, "incomplete_searches": incomplete_searches}


def activity(manager, state):
    job = state.get("active_search")
    if job and job["state"] in {"queued", "running", "paused"}:
        execution = "waiting_for_observations" if manager.blocked_by_observations or job["state"] == "paused" else "queued" if job["state"] == "queued" else "processing"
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
    return {"state": execution, "pause_after_current": state["state"] == "paused" and bool(job and job["state"] in {"queued", "running", "paused"})}


def control(manager, owner, action):
    with manager.lock:
        state = read(owner)
        if action == "pause":
            state.update(state="paused", message="Paused. The current star will finish." if state.get("active_job") else "Paused. Completed results are saved.")
        else:
            state.update(state="running", message="Finding public light curves", next_check=0)
            state.setdefault("created_at", time.time())
        atomic_json(directory(owner) / "survey.json", state)
        return status(owner)


def entry_key(tic, sector):
    return hashlib.sha256(f"{tic}:{sector}".encode()).hexdigest()


def needs_review(signal):
    disposition = signal.get("review", {}).get("disposition", "unreviewed")
    return disposition == "follow-up" or (signal["status"] == "review" and disposition == "unreviewed")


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
    for path in sorted((root() / "surveys").glob("*/survey.json"), key=lambda p: p.stat().st_mtime):
        owner = path.parent.name
        with manager.lock:
            state = read(owner)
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
            if state["state"] not in {"running", "waiting"} or state.get("next_check", 0) > time.time():
                continue
            # Respect manual work and never create another active job for this owner.
            if any(j["state"] in {"queued", "running", "paused"} for j in manager.list(owner)):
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
                        "period_min": .5, "period_max": 15, "trend_days": 2, "mask_known": False, "survey": True})
                except (ArchiveError, ValueError) as exc:
                    state.update(state="paused", message=str(exc))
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
                if current["state"] not in {"running", "waiting"}:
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
                    current.update(state="waiting", next_check=time.time() + 300, message=f"Archive unavailable; retrying in five minutes. {exc}")
                    atomic_json(path, current)
        return


def watch_new_data(manager):
    """Check one unresolved star per minute, at most daily per saved result.

    This runs independently of the full-archive sweep. A new sector is flagged;
    it is not presented as an independent confirmation without measurement.
    """
    now = time.time()
    if getattr(manager, '_next_discovery_watch', 0) > now:
        return
    manager._next_discovery_watch = now + 60
    for path in (root() / 'surveys').glob('*/survey.json'):
        owner = path.parent.name
        with manager.lock:
            if read(owner)['state'] not in {'running', 'waiting'}:
                continue
            entries = sorted((path.parent / 'entries').glob('*.json'), key=lambda p: p.stat().st_mtime)
            chosen = None
            for entry_path in entries:
                entry = json.loads(entry_path.read_text())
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
            for result in job.get('results', []):
                known.update(result.get('followup', {}).get('available_sectors', []))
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
