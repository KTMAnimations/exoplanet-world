"""Account workspaces backed by platform-wide discovery allocation."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
from pathlib import Path
import shutil
import threading
import time
from uuid import UUID, uuid4

from .archive import ArchiveError, SOURCE_URL, field_query, normalize, query
from .linker import associate
from .images import IMAGE_VERSION, prepare_images
from .steps import DISPLAY
from ..rubin.storage import atomic_json, digest, file_hash, now, read_json

DATA = Path(__file__).parent / "data"


class Cancelled(Exception):
    pass


class AsteroidManager:
    def __init__(self, observations_busy=lambda: False, *, root=None):
        self.root = Path(root) if root else Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work"))) / "asteroids"
        self.observations_busy = observations_busy
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.thread, self.lease = None, None
        self.active_paths = set()
        self._offered = {}
        from .shared import SharedQueue
        self.shared = SharedQueue(self)
        from .autonomous import Autonomous
        self.autonomous = Autonomous(self)

    def directory(self, owner, job=None):
        base = self.root / str(UUID(str(owner)))
        return base / str(UUID(str(job))) if job else base

    def catalog(self):
        return read_json(DATA / "sequences.json", {"items": []})

    def benchmark(self):
        return read_json(DATA / "benchmark.json", {"state": "not_run"})

    def jobs(self, owner):
        records = []
        for file in self.directory(owner).glob("*/job.json"):
            record = read_json(file)
            # Automatic contributor workspaces are internal; see autonomous.py.
            if not record or record.get("autonomous"): continue
            if record.get("rubin"):
                # Unidentified tracks this account has not reviewed yet, so every tile with work stays reachable.
                reviews = read_json(file.parent / "reviews.json", {})
                record["waiting"] = sum(t["catalog_status"] == "unmatched" and reviews.get(t["id"], {}).get("decision", "unreviewed") == "unreviewed"
                                        for t in (read_json(file.parent / "result.json") or {}).get("tracks", []))
            records.append(record)
        return sorted(records, key=lambda j: j["created_at"], reverse=True)

    def offer_reviews(self, owner, job):
        # Opening Search hands this account candidates waiting for an independent look,
        # not only after it loads a field. At most every 30 s per job.
        path = self.directory(owner, job)
        record = read_json(path / "job.json") or {}
        if not (record.get("survey") and record.get("execution") == "browser") or time.monotonic() < self._offered.get(path, 0): return
        self._offered[path] = time.monotonic() + 30
        try:
            with self.lock: self.shared.refill_reviews(path)
        except ArchiveError:
            logging.getLogger(__name__).exception("Waiting candidates were not offered; the next refresh retries")

    def get(self, owner, job):
        path = self.directory(owner, job)
        record = read_json(path / "job.json")
        if not record:
            raise ArchiveError("Sequence not found")
        result = read_json(path / "result.json")
        reviews = read_json(path / "reviews.json", {})
        if result:
            result = {**result, "tracks": [{**t, "review": reviews.get(t["id"]),
                "images": self._image_state(path / t["id"]),
                "followup": read_json(path / t["id"] / "followup.json")} for t in result["tracks"]]}
            result["tracks"] = self.shared.decorate(path, result["tracks"])
        work = read_json(path/'device-work.json') if record.get('execution') == 'browser' else None
        return {**record, "shared": bool(record.get('survey') and (self.shared.root/'registry.json').exists()),
                "result": result, "field_manifest": read_json(path / "field-manifest.json"),
                "device_work": work if work and not work.get('committed') and not work.get('superseded') else None}

    @staticmethod
    def _image_state(path):
        state = read_json(path / "images.json", {"state": "not_loaded"})
        if state.get("state") == "unavailable" and state.get("version", 1) < IMAGE_VERSION:
            return {"state": "not_loaded"}
        # Display pixels from before each frame's sky was removed are withheld, so the viewer asks for a new render once.
        if state.get("state") == "ready" and state.get("pixels") and state.get("display", 1) < DISPLAY:
            return {**state, "pixels": False}
        return state

    def create(self, owner, dataset=None, *, search=None, survey=False, execution="server", rubin=False, ztf=None):
        with self.lock:
            if not self.thread or not self.thread.is_alive():
                raise ArchiveError("The asteroid worker is starting; retry in a moment")
            field = None; precovery = None
            if ztf:
                from . import ztf as ztf_search
                precovery = {'designation': ztf_search.clean(ztf)}
                dataset, execution = f"ztf-{ztf_search.slug(precovery['designation'])}", 'server'
            elif rubin:
                from . import rubin_search
                rubin_search.require(owner)
                field = rubin_search.next_field(self, owner)
                dataset, execution = f"rubin-{field['key']}", 'server'
            elif survey:
                previous = next((j for j in self.jobs(owner) if j.get('survey')), None)
                if previous:
                    if execution == 'browser':
                        from .device import migrate
                        migrate(self,self.directory(owner,previous['id']))
                    return self.get(owner,previous['id'])
                dataset = 'blind-archive-survey'
            elif search is not None:
                from .fields import validate
                search = validate(search)
                dataset = f"pixels-{search['date']}-{digest(search)[:12]}"
            elif dataset not in {r["id"] for r in self.catalog()["items"]}:
                raise ArchiveError("Choose a sequence from the archive list")
            existing = self.jobs(owner)
            if any(j["dataset"] == dataset and j["state"] != "failed" for j in existing):
                previous = next(j for j in existing if j["dataset"] == dataset and j["state"] != "failed")
                if execution == 'browser' and previous.get('mode') == 'images':
                    from .device import migrate
                    migrate(self,self.directory(owner,previous['id']))
                return self.get(owner,previous['id'])
            if len(existing) >= 10:
                raise ArchiveError("Keep at most ten sequences in this workspace; export and remove an older sequence first")
            pending = [p for p in self.root.glob("*/*/job.json") if read_json(p)["state"] in {"queued", "running"}]
            if len(pending) >= 10:
                raise ArchiveError("The archive queue is full; retry later")
            if shutil.disk_usage(self.root).free < 1024**3:
                raise ArchiveError("The worker needs more free storage before loading another sequence")
            job = str(uuid4())
            record = {"id": job, "dataset": dataset, "state": "queued", "message": "Waiting for the archive worker", "created_at": now()}
            if search is not None:
                record.update(mode="images", search=search)
            if precovery is not None:
                record.update(mode='images', ztf=precovery, message='Waiting for the ZTF search')
            if field is not None:
                # Rubin tiles run on the server from catalog rows; nothing is shared or downloaded to a device.
                record.update(mode='images', rubin=field, search={'date': field['date'], 'ra': field['ra'], 'dec': field['dec'], 'width_arcmin': 36},
                              message='Waiting for the Rubin search')
            if survey:
                record.update(mode='images', survey={'cursor': 0, 'searched': 0, 'failed': 0, 'known': 0,
                    'unchecked': 0, 'duplicates': 0, 'total': None, 'batch': 0}, message='Finding repeated public exposures')
            if record.get('mode') == 'images': record['execution'] = execution
            if execution == 'browser' and record.get('mode') == 'images':
                record.update(execution='browser',state='ready',message='Load a field to analyze on this device')
            atomic_json(self.directory(owner, job) / "job.json", record)
            return record

    def _update(self, path, **values):
        atomic_json(path / "job.json", {**read_json(path / "job.json"), **values, "updated_at": now()})

    def action(self, owner, job, action, reason=None, *, stream=False, discovery=False, visual=False):
        with self.lock:
            record = self.get(owner, job)
            path = self.directory(owner, job)
            if action == 'heartbeat':
                self.shared.heartbeat(path)
            elif action == 'load':
                from .device import request
                request(self,path,stream=stream,discovery=discovery,visual=visual)
            elif action in {'skip','next'}:
                from .device import skip
                skip(self,path,'Viewed without scientific analysis' if action=='next' else reason,viewed=action=='next')
            elif action == 'continue':
                if not record.get('survey') or record['state'] in {'running','queued'}:
                    raise ArchiveError('Only a completed or stopped archive search can continue')
                if record.get('execution') == 'browser':
                    from .device import request
                    request(self, path, stream=stream)
                else: self._update(path, state='queued', message='Searching more archive fields')
            elif action == "retry":
                incomplete_check = record.get("mode") == "images" and record["state"] == "ready" and bool((record.get("result") or {}).get("known_object_failures"))
                if record["state"] not in {"failed", "cancelled"} and not incomplete_check:
                    raise ArchiveError("Only an interrupted or failed sequence can be retried")
                if record.get('execution') == 'browser':
                    from .device import request
                    request(self, path, stream=stream)
                else: self._update(path, state="queued", message="Waiting to retry archive retrieval")
            elif action == "cancel":
                self.shared.release(path)
                self._update(path, state="cancelled", message="Stopped; saved evidence is retained")
            return self.get(owner, job)

    def review(self, owner, job, track, decision, *, observer_code, reviewer_id):
        with self.lock:
            result = self.get(owner, job).get("result")
            if not result or track not in {t["id"] for t in result["tracks"]}:
                raise ArchiveError("Candidate not found")
            path = self.directory(owner, job) / "reviews.json"
            reviews = read_json(path, {})
            if reviewer_id != owner:
                raise ArchiveError("Reviewer must be the authenticated account")
            if not re.fullmatch(r"[A-Z0-9]{1,10}", observer_code):
                raise ArchiveError("A valid AAVSO observer code is required")
            candidate = next(t for t in result['tracks'] if t['id'] == track)
            previous = candidate.get('review') or reviews.get(track)
            current = {"decision": decision, "observer_code": observer_code, "reviewer_id": reviewer_id}
            if previous and all(previous.get(key) == value for key, value in current.items()):
                reviews[track] = previous
            else:
                history = list((previous or {}).get("history", []))
                if previous:
                    history.append({key: value for key, value in previous.items() if key != "history"})
                reviews[track] = {**current, "updated_at": now(), "history": history}
            self.shared.review(path.parent, track, reviews[track])
            atomic_json(path, reviews)
            followup = path.parent / track / 'followup.json'
            record = read_json(path.parent/'job.json')
            # Rubin tiles hold X05 catalog positions; the DECam adjacent-night search does not apply to them.
            if decision == 'keep' and candidate.get('catalog_status') == 'unmatched' and not record.get('rubin'):
                existing = read_json(followup, {})
                if existing.get('state') not in {'ready', 'queued', 'running'}:
                    from .survey import followup_fields
                    try:
                        fields = followup_fields(candidate)
                        atomic_json(followup, {'state': 'pending' if read_json(path.parent/'job.json').get('execution') == 'browser' else 'queued', 'fields': fields, 'cursor': 0, 'groups': [], 'failures': [],
                            'message': 'Searching additional nights', 'scope': 'Six-arcminute fields around linear extrapolations; incomplete sky coverage. Associations must pass the local orbit checks.'})
                    except (ArchiveError, KeyError, ValueError, IndexError, TypeError):
                        atomic_json(followup, {'state': 'failed', 'fields': [], 'cursor': 0, 'groups': [], 'failures': [],
                            'message': 'The saved measurements cannot support an additional-night search'})
            elif followup.exists():
                atomic_json(followup, {**read_json(followup), 'state': 'cancelled', 'message': 'Classification revised'})
            if record.get('survey') and record.get('execution') == 'browser' and decision != 'unreviewed':
                self.shared.refill_reviews(path.parent)
            if record.get('survey') and record['state'] == 'ready' and record.get('execution') != 'browser':
                waiting = sum(reviews.get(t['id'], {}).get('decision', 'unreviewed') == 'unreviewed' for t in result['tracks'])
                if waiting < 3 and record['survey']['cursor'] < (record['survey'].get('total') or 0):
                    self._update(path.parent, state='queued', message='Refilling the review queue')
            return reviews[track]

    def images(self, owner, job, track):
        with self.lock:
            record = self.get(owner, job)
            if record["state"] not in {"ready", "running", "queued", "cancelled"} or track not in {t["id"] for t in (record.get("result") or {}).get("tracks", [])}:
                raise ArchiveError("Candidate not found or sequence is not ready")
            path = self.directory(owner, job)
            existing = read_json(path / track / "images.json", {})
            # A sequence rendered without current display pixels is rendered again: before they were kept, or before each frame's sky was removed.
            if existing.get("state") in {"queued", "loading"} or (existing.get("state") == "ready" and existing.get("pixels") and existing.get("display", 1) >= DISPLAY):
                return existing
            state = {"state": "queued", "message": "Waiting to retrieve original exposures", **({"previous": existing} if existing.get("state") == "ready" else {})}
            atomic_json(path / track / "images.json", state)
            return state

    def delete(self, owner, job):
        with self.lock:
            record = self.get(owner, job)
            if self.directory(owner, job) in self.active_paths or record["state"] in {"running", "queued"} or any(t.get("images", {}).get("state") in {"queued", "loading"} for t in (record.get("result") or {}).get("tracks", [])):
                raise ArchiveError("Wait for archive retrieval to finish before removing this sequence")
            self.shared.release(self.directory(owner, job))
            shutil.rmtree(self.directory(owner, job))
            return {"removed": True}

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.lease = (self.root / ".supervisor.lock").open("a")
            try:
                fcntl.flock(self.lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.lease.close(); self.lease = None
                return
            self.shared.bootstrap()
            for path in self.root.glob("*/*/job.json"):
                record = read_json(path)
                if record.get('mode') == 'images' and (not record.get('execution') or record.get('survey')):
                    from .device import migrate
                    migrate(self,path.parent)
                if read_json(path)["state"] == "running":
                    self._update(path.parent, state="queued", message="Resuming after worker restart")
            for path in self.root.glob("*/*/*/images.json"):
                if read_json(path).get("state") == "loading":
                    atomic_json(path, {"state": "queued", "message": "Resuming image retrieval"})
            for path in self.root.glob('*/*/*/followup.json'):
                if read_json(path).get('state') == 'running':
                    atomic_json(path, {**read_json(path), 'state': 'queued', 'message': 'Resuming additional-night search'})
            self.stopping.clear()
            self.thread = threading.Thread(target=self._loop, name="asteroid-archive", daemon=True)
            self.thread.start()
            threading.Thread(target=self._recheck_identities, name="asteroid-identities", daemon=True).start()

    def stop(self):
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=70)
        if self.lease and (not self.thread or not self.thread.is_alive()):
            self.lease.close(); self.lease = None

    def checkpoint(self, path, *, server_analysis=False):
        if server_analysis and read_json(path/'job.json').get('execution') == 'browser': raise Cancelled()
        if self.stopping.is_set() or read_json(path / "job.json")["state"] == "cancelled":
            raise Cancelled()
        while self.observations_busy() and read_json(path/"job.json").get("execution") != "browser":
            if self.stopping.wait(1):
                raise Cancelled()
            if read_json(path / "job.json")["state"] == "cancelled":
                raise Cancelled()
        size = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
        if size > 2 * 1024**3 or shutil.disk_usage(self.root).free < 512 * 1024**2:
            raise ArchiveError("Image retrieval paused at the storage limit; existing evidence is retained")

    def _recheck_identities(self):
        # Current JPL orbits for identities SkyBoT leaves ambiguous. Lookups take
        # minutes, so they run on their own thread and outside the lock.
        from . import jpl
        from .findings import apply_recheck, pending_rechecks
        delay = 60
        while not self.stopping.wait(delay):
            delay = 60
            try:
                items = pending_rechecks(self)
                for item in items:
                    if self.stopping.is_set(): return
                    evidence = item["evidence"]
                    if evidence is None:
                        try: evidence = jpl.check(item["track"], item["observer"])
                        except ArchiveError as error: evidence = {"state": "failed", "checked_at": now(), "retry_after": time.time() + 3600, "error": str(error)}
                    apply_recheck(self, item, evidence)
                # Automatic search can queue faster than one batch a minute.
                if len(items) >= 3: delay = 1
            except Exception:
                logging.getLogger(__name__).exception("Asteroid identity recheck will retry")

    def _loop(self):
        while not self.stopping.wait(1):
            try:
                jobs = sorted(self.root.glob("*/*/job.json"), key=lambda p: read_json(p)["created_at"])
                waiting_for_cpu = self.observations_busy()
                device_job = next((p.parent for p in jobs if (j := read_json(p)).get('execution') == 'browser' and j['state'] == 'queued'), None)
                if waiting_for_cpu and not device_job: continue
                # Accepted candidates get their follow-up before refilling an
                # archive batch. Observation jobs retain priority over both.
                followup = next((p for p in sorted(self.root.glob('*/*/*/followup.json')) if read_json(p).get('state') == 'queued' and read_json(p.parent.parent/'job.json').get('execution') != 'browser'), None)
                if followup and not waiting_for_cpu:
                    with self.lock: self.active_paths.add(followup.parent.parent)
                    try: self._followup(followup)
                    finally:
                        with self.lock: self.active_paths.discard(followup.parent.parent)
                    continue
                fair = sorted(jobs, key=lambda p: read_json(p).get('updated_at', read_json(p)['created_at']))
                queued = device_job if waiting_for_cpu else next((p.parent for p in fair if read_json(p)["state"] == "queued"), None)
                if queued:
                    with self.lock:
                        self.active_paths.add(queued)
                    try:
                        self._run(queued)
                    finally:
                        with self.lock:
                            self.active_paths.discard(queued)
                    continue
                images = next((p for p in sorted(self.root.glob("*/*/*/images.json")) if read_json(p).get("state") == "queued"), None)
                if images:
                    with self.lock:
                        self.active_paths.add(images.parent.parent)
                    try:
                        self._images(images)
                    finally:
                        with self.lock:
                            self.active_paths.discard(images.parent.parent)
                else:
                    self._compact_idle(jobs)
            except Exception:
                logging.getLogger(__name__).exception("Asteroid archive queue will retry")

    def _compact_idle(self, jobs):
        from .storage import compact
        # One bounded FITS per idle tick; observation work always has priority.
        with self.lock:
            if self.stopping.is_set() or self.observations_busy():
                return
            for job in jobs:
                if job.parent in self.active_paths or read_json(job)["state"] in {"queued", "running"}:
                    continue
                for path in job.parent.rglob("*.fits"):
                    if compact(path):
                        return

    def _run(self, path):
        try:
            self.checkpoint(path)
            with self.lock:
                self._update(path, state="running", message="Retrieving measured DECam positions")
            record = read_json(path / "job.json")
            if record.get('execution') == 'browser':
                from .device import prepare
                prepare(self,path)
                return
            if record.get('survey'):
                self._survey(path)
                return
            if record.get('ztf'):
                from .ztf import run as ztf_run
                result = ztf_run(record['ztf'], path, lambda: self.checkpoint(path), lambda message: self._update(path, message=message))
                self.checkpoint(path)
                atomic_json(path / "result.json", {**result, 'tracks': []})
                with self.lock:
                    if read_json(path / "job.json")["state"] != "cancelled":
                        usable = sum(1 for i in result['images'] if i.get('available'))
                        self._update(path, state="ready", message=f"{usable} ZTF images hold the prediction · {result['bright_days']} nights brighter than {result['limit_magnitude']:.0f}")
                return
            if record.get('rubin'):
                from .rubin_search import run as rubin_run
                result = rubin_run(record['rubin'], path, lambda: self.checkpoint(path), lambda message: self._update(path, message=message))
                self.checkpoint(path)
                atomic_json(path / "result.json", result)
                with self.lock:
                    if read_json(path / "job.json")["state"] != "cancelled":
                        count = sum(t['catalog_status'] == 'unmatched' for t in result['tracks'])
                        self._update(path, state="ready", message=f"{count} unlinked track{'' if count == 1 else 's'} to confirm · {result['rubin']['candidates']} detections linked from {result['rubin']['visits']} visits")
                return
            if record.get("mode") == "images":
                from .pixels import run
                result = run(record["search"], path, lambda: self.checkpoint(path),
                             lambda message: self._update(path, message=message))
                self.checkpoint(path)
                atomic_json(path / "result.json", result)
                with self.lock:
                    if read_json(path / "job.json")["state"] != "cancelled":
                        count = sum(t['catalog_status'] == 'unmatched' for t in result['tracks'])
                        self._update(path, state="ready", message=f"{count} unmatched candidates ready to inspect")
                return
            rows, provenance = query(field_query(record["dataset"]), path / "source")
            detections, labels, originals = normalize(rows)
            self.checkpoint(path)
            result = associate(detections)
            tracks = []
            by_id = {d["id"]: d for d in detections}
            for track in result.pop("tracks"):
                ids = track["detection_ids"]
                known = {labels[i] for i in ids if labels[i]}
                status = "catalog_match" if len(known) == 1 and all(labels[i] for i in ids) else "conflicting_labels" if len(known) > 1 else "unidentified"
                observations = [{**by_id[i], "date_utc": str(TimeUTC(by_id[i]["mjd_utc"])),
                    "exptime": float(originals[i]["exptime"]), "source_group": originals[i]["groupid"],
                    "catalog_id": labels[i], "expname": originals[i]["expname"]} for i in ids]
                tracks.append({**track, "id": digest(ids)[:20], "catalog_status": status,
                    "catalog_id": next(iter(known)) if status == "catalog_match" else None,
                    "observations": observations})
            # The default sequence opens on an explicitly cataloged reference
            # with five verified archive images. This affects presentation only:
            # labels never enter the matcher or change its returned tracks.
            reference = "D4710" if record["dataset"] == "DEC16A_20160503_8b7587f-VR-120357S" else None
            tracks.sort(key=lambda t: (not (reference and t["catalog_id"] == reference),
                                      t["catalog_status"] != "unidentified", t["id"]))
            atomic_json(path / "result.json", {**result, "tracks": tracks, "source": provenance,
                "source_url": SOURCE_URL, "created_at": now(), "method": "same-night-linear-v1",
                "observatory": {"mpc_code": "W84", "telescope": "Blanco / DECam"}, "time_scale": "UTC",
                "method_sha256": file_hash(Path(__file__).parent / "linker.py"),
                "scope": "Associations of preselected archive detections. Unidentified does not mean newly discovered. No orbit has been fitted."})
            self.checkpoint(path)
            with self.lock:
                if read_json(path / "job.json")["state"] != "cancelled":
                    self._update(path, state="ready", message=f"{len(tracks)} tracks ready to inspect")
        except Cancelled:
            if self.stopping.is_set() and read_json(path / "job.json")["state"] != "cancelled":
                self._update(path, state="queued", message="Waiting to resume")
        except Exception as exc:
            self.shared.release(path, failed=True)
            message = str(exc) if isinstance(exc, (ArchiveError, ValueError)) else "Archive analysis failed; retry this saved sequence"
            failures = read_json(path / "field-manifest.json", {}).get("failed_exposures", [])
            if failures and "Fewer than four" in message:
                reasons = {f["reason"] for f in failures}
                if reasons == {"The complete field is not covered by the image and aligned quality mask"}:
                    message = "This field crosses an image edge. Shift the coordinates or choose another field; the failed exposures are included in Export."
            with self.lock:
                if read_json(path / "job.json")["state"] != "cancelled":
                    self._update(path, state="failed", message=message)

    def _survey(self, path):
        from .survey import plan, duplicate, BATCH_FIELDS, REVIEW_BUFFER
        from .pixels import run
        inventory = read_json(path/'search-plan.json')
        if not inventory:
            self._update(path, message='Finding repeated public exposures')
            inventory = plan(path/'planning', lambda: self.checkpoint(path, server_analysis=True))
            atomic_json(path/'search-plan.json', inventory)
        record = read_json(path/'job.json'); status = record['survey']
        saved_result = read_json(path/'result.json')
        if saved_result and saved_result.get('survey_checkpoint'):
            status = saved_result['survey_checkpoint']
        if status['cursor'] >= len(inventory['fields']):
            self._update(path, message='Finding more repeated exposures')
            older = plan(path/'planning', lambda: self.checkpoint(path, server_analysis=True), before=inventory.get('inventory_cursor'))
            existing = {(f['date'], f['ra'], f['dec']) for f in inventory['fields']}
            additions = [f for f in older['fields'] if (f['date'],f['ra'],f['dec']) not in existing]
            if not additions: raise ArchiveError('No additional archive fields were found in this inventory. Try a custom field.')
            inventory['fields'] += additions; inventory['sources'] += older['sources']; inventory['inventory_cursor'] = older['inventory_cursor']
            inventory['sha256'] = digest([inventory['fields'],inventory['sources']]); atomic_json(path/'search-plan.json', inventory)
        status.update(total=len(inventory['fields']), batch=status.get('batch', 0)+1)
        result = saved_result or {'tracks': [], 'coordinate_frame': 'ICRS', 'time_scale': 'UTC',
            'observatory': {'mpc_code': 'W84', 'telescope': 'Blanco / DECam'}, 'detections': 0, 'ambiguous_tracks': 0,
            'source': {'sha256': inventory['sha256'], 'retrieved_at': now()}, 'fields': [],
            'scope': inventory['scope']+' Unmatched is unconfirmed. Known objects are excluded, not relabelled as discoveries.'}
        result['source']['sha256'] = inventory['sha256']
        batch = 0
        while status['cursor'] < len(inventory['fields']) and batch < BATCH_FIELDS:
            self.checkpoint(path, server_analysis=True)
            reviews = read_json(path/'reviews.json', {})
            waiting = sum(reviews.get(t['id'], {}).get('decision', 'unreviewed') == 'unreviewed' for t in result['tracks'])
            if waiting >= REVIEW_BUFFER: break
            index = status['cursor']; field = inventory['fields'][index]; directory = path/'fields'/f'{index:04d}'
            self._update(path, survey=status, message=f'Searching field {index+1} / {len(inventory["fields"])}')
            summary = {'index': index, 'search': field}
            try:
                measured = read_json(directory/'result.json')
                if not measured:
                    measured = run(field, directory, lambda: self.checkpoint(path, server_analysis=True),
                        lambda message: self._update(path, message=f'Field {index+1} / {len(inventory["fields"])} · {message}'))
                    atomic_json(directory/'result.json', measured)
                new = 0
                for track in measured['tracks']:
                    if track['catalog_status'] == 'catalog_match': status['known'] += 1; continue
                    if track['catalog_status'] != 'unmatched': status['unchecked'] += 1; continue
                    if any(duplicate(track, previous) for previous in result['tracks']): status['duplicates'] += 1; continue
                    target = path/track['id']; target.mkdir(exist_ok=True)
                    for image in (directory/track['id']).glob('*'):
                        if image.is_file() and (image.suffix == '.png' or image.name == 'images.json'): shutil.copyfile(image, target/image.name)
                    result['tracks'].append({**track, 'search_field': field, 'survey_field': index}); new += 1
                status['searched'] += 1; result['detections'] += measured.get('detections', 0)
                summary.update(state='ready', candidates=new, source_sha256=digest(measured))
            except ArchiveError as exc:
                status['failed'] += 1; summary.update(state='failed', reason=str(exc))
            result['fields'].append(summary); status['cursor'] += 1; batch += 1
            result['survey_checkpoint'] = dict(status)
            # Publish only complete fields; every reviewable track has real images.
            atomic_json(path/'result.json', result)
            self._update(path, survey=status)
        self.checkpoint(path, server_analysis=True)
        reviews = read_json(path/'reviews.json', {})
        waiting = sum(reviews.get(t['id'], {}).get('decision', 'unreviewed') == 'unreviewed' for t in result['tracks'])
        continuing = waiting < REVIEW_BUFFER and status['cursor'] < len(inventory['fields'])
        self._update(path, state='queued' if continuing else 'ready', survey=status,
            message=f'{len(result["tracks"])} candidates · {status["searched"]} fields searched · {status["known"]} known objects excluded')

    def followup_action(self, owner, job, track, action, *, stream=False):
        with self.lock:
            record = self.get(owner, job)
            candidate = next((t for t in (record.get('result') or {}).get('tracks', []) if t['id'] == track), None)
            if not candidate or (candidate.get('review') or {}).get('decision') != 'keep':
                raise ArchiveError('An accepted candidate is required')
            path = self.directory(owner,job)/track/'followup.json'; state = read_json(path)
            if not state: raise ArchiveError('Additional-night search not found')
            if action == 'load':
                from .device import request
                request(self,self.directory(owner,job),track,stream=stream)
                return state
            if action == 'retry':
                if state['state'] not in {'failed','cancelled'}: raise ArchiveError('Only a stopped or failed search can retry')
                if not state.get('fields'): raise ArchiveError('No valid additional-night search positions are available')
                state.update(state='queued', message='Resuming additional-night search')
            else: state.update(state='cancelled', message='Additional-night search stopped')
            atomic_json(path,state); return state

    def _followup(self, state_path):
        from .pixels import run
        path, track_id = state_path.parent.parent, state_path.parent.name
        state = read_json(state_path)
        def checkpoint():
            self.checkpoint(path, server_analysis=True)
            if read_json(state_path).get('state') == 'cancelled' or read_json(path/'reviews.json', {}).get(track_id, {}).get('decision') != 'keep':
                raise Cancelled()
        try:
            checkpoint(); state['state'] = 'running'; atomic_json(state_path, state)
            while state['cursor'] < len(state['fields']):
                checkpoint(); index = state['cursor']; search = state['fields'][index]
                state['message'] = f'Searching additional night {index+1} / {len(state["fields"])}'; atomic_json(state_path, state)
                directory = state_path.parent/'nights'/f'{index:02d}'
                try:
                    result = read_json(directory/'result.json')
                    if not result:
                        result = run(search, directory, checkpoint)
                        atomic_json(directory/'result.json', result)
                    candidates = [t for t in result['tracks'] if t['catalog_status'] == 'unmatched']
                    if candidates: state['groups'].append({'date': search['date'], 'tracks': candidates, 'source_sha256': digest(result)})
                    else: state['failures'].append({'date': search['date'], 'reason': 'Known-object checks incomplete' if result.get('known_object_failures') else 'No unmatched tracklets in this searched field'})
                except ArchiveError as exc: state['failures'].append({'date': search['date'], 'reason': str(exc)})
                checkpoint(); state['cursor'] += 1; atomic_json(state_path, state)
            state.update(state='ready', message='Additional-night search complete'); atomic_json(state_path, state)
        except Cancelled:
            if read_json(state_path).get('state') != 'cancelled':
                atomic_json(state_path, {**state, 'state': 'queued' if self.stopping.is_set() else 'cancelled'})
        except Exception as exc:
            atomic_json(state_path, {**state, 'state': 'failed', 'message': str(exc) if isinstance(exc, ArchiveError) else 'Additional-night search failed'})

    def export(self, owner, job):
        record = self.get(owner, job)
        path = self.directory(owner, job)
        if record.get('execution') == 'browser':
            record['human_findings'] = [read_json(p) for p in sorted((path/'device').glob('*/findings/*.json'))]
            record['device_packets'] = [read_json(p) for p in sorted((path/'device').glob('*/packet.json'))]
            record['device_source_files'] = [read_json(p) for p in sorted((path/'device').glob('*/file-*.json'))]
            record['viewed_fields'] = [read_json(p) for p in sorted((path/'fields').glob('*/viewed.json'))]
            record['device_failures'] = [read_json(p) for p in sorted((path/'device').glob('*/failure.json'))]
        if record.get('survey'):
            record['search_plan'] = read_json(path/'search-plan.json')
            record['field_results'] = [read_json(p) for p in sorted((path/'fields').glob('*/result.json'))]
            record['failed_field_evidence'] = [{'field': p.parent.name, 'manifest': read_json(p)}
                for p in sorted((path/'fields').glob('*/field-manifest.json')) if not (p.parent/'result.json').exists()]
        return record

    def _images(self, state_path):
        path, track_id = state_path.parent.parent, state_path.parent.name
        previous = (read_json(state_path) or {}).get("previous")  # An earlier render without display pixels, kept if this one fails.
        try:
            self.checkpoint(path)
            atomic_json(state_path, {"state": "loading", "message": "Checking and aligning original exposures", **({"previous": previous} if previous else {})})
            track = next(t for t in read_json(path / "result.json")["tracks"] if t["id"] == track_id)
            if read_json(path / "job.json").get('rubin'):
                from .rubin_search import images as rubin_images
                rubin_images(track, state_path.parent, lambda: self.checkpoint(path))
            else:
                prepare_images(track["observations"], state_path.parent, lambda: self.checkpoint(path))
        except Cancelled:
            if self.stopping.is_set(): atomic_json(state_path, {"state": "queued", "message": "Image retrieval interrupted", **({"previous": previous} if previous else {})})
            else: atomic_json(state_path, previous or {"state": "unavailable", "version": IMAGE_VERSION, "message": "Image retrieval interrupted"})
        except Exception as exc:
            atomic_json(state_path, previous or {"state": "unavailable", "version": IMAGE_VERSION, "message": str(exc) if isinstance(exc, ArchiveError) else "Images could not be verified; retry image retrieval"})


def TimeUTC(mjd):
    from astropy.time import Time
    return Time(mjd, format="mjd", scale="utc").isot + "Z"
