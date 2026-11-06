from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
from threading import Event, RLock, Thread
import time
from uuid import UUID, uuid4

from .archive import atomic_json, root
from . import ledger
from .limits import CapacityError, check_capacity, disk_bytes, evidence_bytes, EVIDENCE_BYTES, JOB_BYTES, FREE_BYTES

ACTIVE = {"queued", "running", "paused"}
# Internal execution identity, never an account or a source of private assessments.
SHARED_OWNER = "00000000-0000-4000-8000-000000000001"


class QueueFull(ValueError):
    """Transient admission pressure; durable stage intents remain pending."""


def local_search(request):
    return (request.get('shared') and request.get('survey') and request.get('operation', 'search') == 'search'
            and (not request.get('parent_job') or request.get('cache_rebuild_of')) and not request.get('investigation_id'))


def local_search_count():
    now = time.time()
    return sum(bool(local_search(row['data'])) and
               ((row['state'] == 'queued' and row['ready'] <= now) or bool(row['data'].get('remote_execution')))
               for row in ledger.jobs(shared=True, operation='search', state=ACTIVE))


def storage_available():
    """Cheap wake hint; admission still checks and reserves the actual allowance."""
    from . import limits
    return (ledger.evidence_bytes() + ledger.reserved_bytes() + limits.JOB_BYTES <= limits.EVIDENCE_BYTES
            and shutil.disk_usage(root()).free >= limits.FREE_BYTES + limits.JOB_BYTES)


def identifier(value):
    return str(UUID(str(value)))


class DiscoveryManager:
    """Durable indexed queues and a bounded, low-priority numerical worker pool."""
    def __init__(self, reductions_busy=lambda: False):
        self.lock = RLock()
        self.stopping = Event()
        self.busy = reductions_busy
        self.thread = None
        self.process = None
        self.current = None
        self.blocked_by_observations = False
        self.worker_count = max(1, min(8, int(os.environ.get("EXOPLANET_WORLD_DISCOVERY_WORKERS", os.environ.get("EXORELAY_DISCOVERY_WORKERS", "2")))))
        self._pool = None
        self._maintenance = None
        self._supervisor_lock = None
        self._compression_thread = None
        from .remote_metadata import AssignmentMetadata
        self.assignment_metadata = AssignmentMetadata()

    def directory(self, owner, job, *, restore=True, touch=False):
        owner, job = identifier(owner), identifier(job)
        shared = root() / "shared" / "jobs" / job
        directory = shared if owner == SHARED_OWNER or (shared / "job.json").exists() else root() / "jobs" / owner / job
        if restore:
            from .compression import restore as restore_evidence
            restore_evidence(directory, touch=touch)
        return directory

    def reviews(self, owner, job):
        return root() / "surveys" / identifier(owner) / "reviews" / f"{identifier(job)}.json"

    def assessment(self, owner, job):
        owner = identifier(owner)
        if not job.get("shared"):
            if identifier(job['owner']) != owner:
                raise FileNotFoundError('Search not found.')
            if job.get('parent_job'):
                parent = self.read(owner, job['parent_job'])
                if parent.get('shared') or identifier(parent['owner']) != owner:
                    raise FileNotFoundError('Private parent search not found.')
                return self.assessment(owner, parent)
            return job.get("saved", {})
        if identifier(owner) == SHARED_OWNER:
            return {}
        path = self.reviews(owner, job["id"])
        if path.exists():
            return json.loads(path.read_text())
        if job.get('cache_rebuild_of'):
            return {}
        if job.get("parent_job"):
            return self.assessment(owner, self.read(owner, job["parent_job"]))
        # Only the originating account can inherit its assessments on reused evidence.
        if job.get("legacy_job"):
            legacy = root() / "jobs" / identifier(owner) / identifier(job["legacy_job"]) / "job.json"
            if legacy.exists():
                return json.loads(legacy.read_text()).get("saved", {})
        return {}

    def read(self, owner, job):
        path = self.directory(owner, job, restore=False) / "job.json"
        if not path.exists():
            raise FileNotFoundError("Search not found.")
        return json.loads(path.read_text())

    def all_jobs(self):
        return ledger.job_paths()

    def wake_storage_waiters(self):
        """Released reservations can wake delayed jobs before their retry deadline."""
        with self.lock:
            if self.stopping.is_set(): return 0
            now = time.time()
            waiting = [row for row in ledger.jobs(state='queued')
                       if row['data'].get('pause_reason') == 'storage' and row['ready'] > now]
            if not waiting or not storage_available(): return 0
            from .survey import enabled
            shared_enabled = enabled()
            count = 0
            for row in waiting:
                job = row['data']
                if (job.get('shared') or job.get('operation') == 'investigate') and not shared_enabled:
                    continue
                job.update(capacity_retry_at=0, pause_reason=None, message='Queued')
                atomic_json(Path(row['path']), job)
                count += 1
            return count

    def start(self):
        with self.lock:
            if self.thread is not None:
                return
            if self._maintenance and self._maintenance.is_alive():
                raise RuntimeError('Discovery is still finishing the previous archive request. Retry shortly.')
            import fcntl
            self._supervisor_lock = (root()/'.supervisor.lock').open('a')
            try:
                fcntl.flock(self._supervisor_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                self._supervisor_lock.close(); self._supervisor_lock=None
                raise RuntimeError('Another discovery supervisor already owns this runtime.')
            try:
                from .survey import initialize_control
                initialize_control()
                ledger.reconcile()
                if hasattr(self, 'contributors'):
                    self.contributors.start()
                    self.contributors.recover()
                for path in self.all_jobs():
                    job = json.loads(path.read_text())
                    from .remote import restore
                    if restore(self, job):
                        continue
                    if job["state"] in ACTIVE:
                        job.pop('remote_execution', None)
                        if job.get("survey") and not job.get("shared") and job.get("operation") != "investigate":
                            job.update(state="complete" if list(path.parent.glob("result-*.json")) else "cancelled", message="Continued by the shared survey. Saved evidence is retained.")
                        else:
                            job.update(state="queued", message="Resuming after server restart", pause_reason=None)
                        atomic_json(path, job)
                for row in ledger.jobs(state={'complete','failed'}):
                    job = row['data']
                    if job.get('science_version') == ledger.SCIENCE_VERSION and not job.get('stages_queued'):
                        try: self.completed_stages(job)
                        except (ValueError,CapacityError): pass
                self.stopping = Event()
                if self.assignment_metadata.closed:
                    from .remote_metadata import AssignmentMetadata
                    self.assignment_metadata = AssignmentMetadata()
                self.thread = Thread(target=self._loop, name="tess-discovery", daemon=True)
                self.thread.start()
                from .compression import start as start_compression
                start_compression(self)
            except BaseException:
                self._supervisor_lock.close(); self._supervisor_lock=None
                raise


    def stop(self):
        self.stopping.set()
        self.assignment_metadata.close()
        if hasattr(self, 'contributors'):
            self.contributors.close()
        with self.lock:
            self._terminate()
            if self._pool:
                self._pool.stop()
        if self.thread:
            self.thread.join(timeout=8)
            if self.thread.is_alive():
                raise RuntimeError('Discovery supervisor is still stopping; its runtime lease is retained.')
        self.thread = None
        if self._maintenance:
            self._maintenance.join(timeout=1)
        if self._compression_thread:
            self._compression_thread.join(timeout=8)
            if self._compression_thread.is_alive():
                raise RuntimeError('Discovery storage is still stopping; its runtime lease is retained.')
            self._compression_thread = None
        if self._supervisor_lock and not (self._maintenance and self._maintenance.is_alive()):
            self._supervisor_lock.close(); self._supervisor_lock=None

    def list(self, owner, include_shared=True, limit=None, *, state=None, operation=None):
        owner = identifier(owner)
        with self.lock:
            rows = ledger.jobs(owner=owner,limit=limit,newest=True,state=state,operation=operation)
            if include_shared and owner != SHARED_OWNER:
                rows.extend(ledger.jobs(shared=True,limit=limit,newest=True,state=state,operation=operation))
            result = []
            for row in sorted(rows, key=lambda row: row['created'], reverse=True)[:limit]:
                job = row['data']
                job['saved'] = self.assessment(owner, job)
                result.append({k: v for k, v in job.items() if k not in {'owner', 'legacy_job'}})
            return result

    def create(self, owner, request):
        with self.lock:
            owner = identifier(owner)
            from .retention import require_parent
            request = require_parent(self, owner, request)
            key = ledger.request_key(request)
            active = [row['data'] for row in ledger.jobs(owner=owner, state=ACTIVE)]
            for current in active:
                if current.get('request_key') == key:
                    return current
            # Manual searches retain the per-account limit. Independent evidence
            # stages and shared searches have their own bounded queue slots.
            if active and not request.get('shared') and request.get('operation', 'search') == 'search':
                raise ValueError("Finish or cancel your current discovery search first.")
            if not request.get('survey') and not request.get('parent_job') and ledger.job_count(owner, manual=True, since=time.time()-3600) >= 12:
                raise ValueError("Discovery allows 12 searches per account per hour. Continue reviewing your saved results.")
            from .remote import capacity
            remote_slots = capacity()
            queue_limit = max(12, (self.worker_count + remote_slots) * 4)
            # Keep a bounded ready supply for computers while server-only stages
            # wait on foreground reductions. Existing initial jobs use the reserve.
            # Without a computer, new stars keep one place per server worker inside
            # the cap: a follow-up backlog that took every place stopped the survey
            # for over a day.
            if not local_search(request):
                queue_limit -= (max(0, remote_slots * 2 - local_search_count()) if remote_slots
                                else max(0, self.worker_count - ledger.fresh_search_count()))
            # The investigation scheduler bounds admission to the server pool size.
            if ledger.job_count(active=True) >= queue_limit and not request.get('cache_rebuild_of') and request.get('operation') != 'investigate':
                raise QueueFull("The discovery queue is full. Try again shortly.")
            if not request.get('survey') and not request.get('parent_job') and ledger.job_count(owner, manual=True) >= 200:
                raise ValueError("Your discovery library is full. Export and delete an old search first.")
            check_capacity()
            job = {**request, "id": str(uuid4()), "owner": identifier(owner), "state": "queued", "message": "Queued", "progress": 0,
                   "created_at": time.time(), "saved": {}, "operation": request.get("operation", "search"), "attempts": 0,
                   "request_key": key, "science_version": ledger.SCIENCE_VERSION}
            atomic_json(self.directory(owner, job["id"]) / "job.json", job)
            if job.get('operation') == 'investigate' or job.get('investigation_id') or any(
                    job.get(field) for field in ('parent_job', 'checks_job', 'recheck_basis', 'source_job', 'reuse_job')):
                self._evidence_cache_profile = None
                self._evidence_cache_epoch = getattr(self, '_evidence_cache_epoch', 0)+1
            return job

    def activity_status(self, owner, job_id):
        """Read atomic progress records without waiting for queue maintenance or restoring evidence."""
        job = self.read(owner, job_id)
        progress = self.directory(owner, job_id, restore=False) / 'progress.json'
        if job['state'] == 'running':
            try:
                job.update(json.loads(progress.read_text()))
            except FileNotFoundError:
                pass
        fields = {'id', 'state', 'message', 'progress', 'targets', 'sectors', 'operation',
                  'investigation_id', 'pause_reason', 'shared'}
        return {key: value for key, value in job.items() if key in fields}

    def status(self, owner, job_id, detail=True):
        with self.lock:
            job = self.read(owner, job_id)
            directory = self.directory(owner, job_id, restore=detail or job['state'] == 'running', touch=detail)
            if job["state"] == "running" and (directory / "progress.json").exists():
                job.update(json.loads((directory / "progress.json").read_text()))
            if detail:
                from .retention import status as evidence_status
                job['evidence'] = evidence_status(self, job, owner)
                job["results"] = [json.loads(p.read_text()) for p in sorted(directory.glob("result-*.json"))]
                job["pixels"] = [json.loads(p.read_text()) | {"tic": p.name.split("-")[1]} for p in sorted(directory.glob("pixels-*.json"))]
                if (directory / 'investigation.json').exists():
                    job['investigation'] = json.loads((directory / 'investigation.json').read_text())
            if detail and job.get("shared"):
                from .survey import directory as survey_directory, entry_key
                original = job
                visited = set()
                while original.get('parent_job') and original['id'] not in visited:
                    visited.add(original['id'])
                    original = self.read(owner,original['parent_job'])
                # Catalog-seeded investigations (Second look TCEs) have no survey sector and no survey entry.
                entry = (survey_directory(SHARED_OWNER) / "entries" / f"{entry_key(original['targets'][0], original['sectors'][0])}.json"
                         if original.get('targets') and original.get('sectors') else None)
                if entry and entry.exists():
                    entry_ledger = json.loads(entry.read_text())
                    job["followups"] = entry_ledger.get("followups", [])
                    job["latest_recheck"] = entry_ledger.get("latest_recheck") if entry_ledger.get("latest_recheck") != job_id else None
                    job["rechecks"] = entry_ledger.get("rechecks", [])
            if detail:
                job['stage_jobs'] = [{k: v for k, v in row['data'].items() if k in {'id', 'operation', 'state', 'message', 'created_at', 'parent_job'}}
                                     for row in ledger.descendant_jobs(job_id)]
            job["saved"] = self.assessment(owner, job)
            if job.get('remote_execution'):
                job['execution'] = {'kind': 'local'}
            return {k: v for k, v in job.items() if k not in {"owner", "legacy_job", "remote_execution", "remote_receipt"}}

    def request_details(self, owner, job_id, retry=False):
        from .retention import request
        with self.lock:
            request(self, owner, job_id, retry)
            return self.status(owner, job_id)

    def save(self, owner, job_id, tic, rank, disposition, notes, reason=None):
        with self.lock:
            job = self.read(owner, job_id)
            result_path = self.directory(owner, job_id) / f"result-{tic}.json"
            if not result_path.exists() or rank not in [c["rank"] for c in json.loads(result_path.read_text())["candidates"]]:
                raise ValueError("Candidate not found.")
            visited = set()
            while job.get("parent_job") and not job.get('cache_rebuild_of'):
                # Follow-ups measure the same ranked signals. Keep account-only
                # decisions consistent between the new evidence and survey list.
                # A repair can add a hypothesis absent from the original search;
                # validate it above against the child, then store its assessment
                # under the shared lineage without requiring an absent parent row.
                if job['id'] in visited:
                    raise ValueError('Inconsistent evidence lineage.')
                visited.add(job['id'])
                job = self.read(owner, job['parent_job'])
            saved = self.assessment(owner, job)
            # A rejection may name why, with the same reasons as Second look.
            saved[f"{tic}:{rank}"] = {"disposition": disposition, "notes": notes, "updated_at": time.time(),
                                      **({"reason": reason} if reason and disposition == "rejected" else {})}
            from .retention import pin
            pin(self, job, disposition == 'follow-up' or bool(notes))
            if job.get("shared"):
                atomic_json(self.reviews(owner, job['id']), saved)
            else:
                job["saved"] = saved
                atomic_json(self.directory(owner, job['id']) / "job.json", job)
                from .survey import sync_review
                sync_review(self, owner, job)
            return self.status(owner, job_id)

    def pixels(self, owner, job_id, tic, rank, sector):
        with self.lock:
            job = self.read(owner, job_id)
            from .retention import expired, request, DetailsPending
            if expired(job):
                request(self, owner, job_id)
                raise DetailsPending('Waiting for locally rebuilt details.')
            directory = self.directory(owner, job_id)
            if (directory / f"pixels-{tic}-{rank}-{sector}.json").exists():
                return self.status(owner, job_id)
            if any(j["state"] in ACTIVE for j in self.list(owner, include_shared=job.get("shared", False))):
                raise ValueError("Finish or cancel your current search before requesting pixels.")
            result = directory / f"result-{tic}.json"
            if not result.exists():
                raise ValueError("Screen this target first.")
            payload = json.loads(result.read_text())
            if rank not in [c["rank"] for c in payload["candidates"]] or sector not in [p["sector"] for p in payload["products"]]:
                raise ValueError("Candidate or sector not found.")
            if ledger.job_count(active=True) >= max(12, self.worker_count * 4):
                raise ValueError("The discovery queue is full. Try again shortly.")
            if time.time() - job.get("last_pixel_request", 0) < 60:
                raise ValueError("Wait a minute before requesting another pixel cutout.")
            job.update(state="queued", message="Queued for TESScut", operation="pixels", pixel_request=[tic, rank, sector], progress=0,
                       attempts=0, last_pixel_request=time.time())
            job.pop('local_only', None)
            job.pop("pixel_error", None)
            (directory / "outcome.json").unlink(missing_ok=True)
            atomic_json(directory / "job.json", job)
            return self.status(owner, job_id)

    def cancel(self, owner, job_id):
        with self.lock:
            job = self.read(owner, job_id)
            if job.get("shared"):
                raise ValueError("Shared searches cannot be cancelled. Pause the survey instead.")
            if job["state"] in ACTIVE:
                if self._pool:
                    self._pool.cancel(identifier(job_id))
                if self.current == (identifier(owner), identifier(job_id)):
                    self._terminate()
                job.update(state="cancelled", message="Search cancelled; completed targets are saved")
                atomic_json(self.directory(owner, job_id) / "job.json", job)
            return self.status(owner, job_id)

    def delete(self, owner, job_id):
        import shutil
        with self.lock:
            job = self.read(owner, job_id)
            if job.get("shared"):
                raise ValueError("Shared evidence is retained. Screen out a signal to change your own results.")
            if job["state"] in ACTIVE:
                raise ValueError("Cancel this search before deleting it.")
            from .investigations import visible
            if any(str(job_id) in {record.get('parent_job'), record.get('source_job'), record.get('job_id'),
                                   *(attempt['job_id'] for attempt in record.get('history', []))}
                   for record in visible(owner)):
                raise ValueError("This search is part of a saved investigation and must be retained.")
            if ledger.jobs(parent=job_id):
                raise ValueError('This search is referenced by saved follow-up evidence. Delete its child evidence first.')
            shutil.rmtree(self.directory(owner, job_id))
            ledger.forget_job(job_id)

    def _terminate(self):
        process = self.process
        if process and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGCONT)
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=2)
            except ProcessLookupError:
                pass

    def enqueue_stage(self, owner, parent_job, operation, **extra):
        """Idempotent immutable child evidence; never mutates a parent's result."""
        owner, parent_job = identifier(owner), identifier(parent_job)
        if operation not in {'followup', 'source', 'render', 'recheck'}:
            raise ValueError('Unknown discovery evidence stage.')
        with self.lock:
            parent = self.read(owner, parent_job)
            if parent.get('state') != 'complete' and not (operation=='source' and parent.get('state')=='failed' and any(self.directory(owner,parent_job).glob('result-*.json'))):
                raise ValueError('Wait for this search to finish before requesting another evidence stage.')
            request = {k: parent[k] for k in ('targets', 'sectors', 'source', 'period_min', 'period_max', 'trend_days', 'mask_known', 'extended_search') if k in parent}
            request.update(parent_job=parent_job, operation=operation, shared=bool(parent.get('shared')), survey=bool(parent.get('survey')), **extra)
            if operation == 'source':
                from .stage_policy import source_identity
                request.update(source_identity())
            execution_owner = parent['owner']
            key = ledger.stage_request(execution_owner,request)
            for row in ledger.jobs(owner=execution_owner, operation=operation, parent=parent_job):
                if row['request_key'] == key and row['state'] in {*ACTIVE, 'complete'}:
                    ledger.stage_enqueued(key,row['id'])
                    return self.status(owner, row['id'], detail=False)
            job = self.create(execution_owner, request)
            ledger.stage_enqueued(key,job['id'])
            return job

    def request_render(self, owner, job_id):
        child = self.enqueue_stage(owner, job_id, 'render')
        return self.status(owner, job_id) | {'render_job': child['id']}

    def drain_stages(self, stopping=None):
        stopping = stopping or self.stopping
        for row in ledger.pending_stages():
            with self.lock:
                if stopping.is_set(): return
                try:
                    job = self.create(row['owner'],row['data'])
                    ledger.stage_enqueued(row['key'],job['id'])
                except (ValueError,CapacityError):
                    break
        from .stage_policy import source_configuration, MAX_AUTOMATIC_RETRIES
        for retry in ledger.due_source_retries():
            with self.lock:
                if stopping.is_set(): return
                attempts = retry['attempts'] if retry['config'] == source_configuration() else -1
                if attempts >= MAX_AUTOMATIC_RETRIES:
                    ledger.defer_source_retry(retry['parent'],time.time()+86400)
                    continue
                try:
                    self.enqueue_stage(retry['owner'],retry['parent'],'source',source_retry_attempt=attempts+1)
                    ledger.defer_source_retry(retry['parent'],time.time()+86400)
                except FileNotFoundError:
                    ledger.defer_source_retry(retry['parent'],1e30)
                except (ValueError,CapacityError):
                    break

    def completed_stages(self, job):
        """Persist downstream work after the numerical result has been saved."""
        def enqueue(operation, **extra):
            try:
                self.enqueue_stage(job['owner'], job['id'], operation, **extra)
            except (QueueFull, CapacityError):
                # enqueue_stage persisted the intent before trying admission.
                # The outbox will drain later; reconciliation can safely proceed.
                pass
        if job.get('cache_rebuild_of'):
            job['stages_queued'] = True
            job['evidence_cache'] = {**job.get('evidence_cache', {}), 'accessed_at': time.time()}
            atomic_json(self.directory(job['owner'],job['id'],restore=False)/'job.json',job)
            return
        operation = job.get('operation','search')
        if job.get('state') not in ({'complete','failed'} if operation in {'followup','source'} else {'complete'}) or job.get('stages_queued'):
            return
        from .compression import result_documents
        directory = self.directory(job['owner'],job['id'],restore=False)
        if operation in {'search','recheck'}:
            results = [result for _, result in result_documents(directory)]
            from .catalog_policy import followup_eligible
            eligible = [r for r in results if any(followup_eligible(c) for c in r.get('candidates',[]))]
            if not eligible:
                return
            if any(r.get('followup', {}).get('status') == 'pending' for r in eligible):
                from .survey import entry_key
                enqueue('followup', initial_followup=True,
                        parent_key=entry_key(job['targets'][0], job['sectors'][0]))
            elif operation == 'recheck':
                enqueue('source', parent_key=job.get('parent_key'))
            else:
                return
        elif operation == 'followup':
            results = [result for _, result in result_documents(directory)]
            from .catalog_policy import followup_eligible
            if not any(r.get('followup', {}).get('status') != 'not_requested' and any(followup_eligible(c) for c in r.get('candidates',[])) for r in results):
                return
            enqueue('source', parent_key=job.get('parent_key'))
        elif operation == 'source':
            from .stage_policy import source_needs_retry, MAX_AUTOMATIC_RETRIES
            results = [result for _, result in result_documents(directory)]
            retry = source_needs_retry(job,results)
            job.update(source_retry_after=time.time()+86400 if retry else 1e30,
                       source_retry_status=('retry_limit_reached' if job.get('source_retry_attempt',0) >= MAX_AUTOMATIC_RETRIES else 'scheduled') if retry else 'not_needed')
        job['stages_queued'] = True
        atomic_json(self.directory(job['owner'],job['id'],restore=False)/'job.json',job)

    def _loop(self):
        from .execution import WorkerPool
        self._pool = WorkerPool(self)
        next_maintenance = 0.
        next_remote = 0.
        next_refill = 0.
        self._next_storage_reconciliation = time.monotonic()+3600
        stopping = self.stopping
        while not stopping.wait(.25):
            try:
                from .survey import enabled, advance, watch_new_data, refill_cached
                self.blocked_by_observations = bool(self.busy())
                with self.lock:
                    if time.monotonic() >= next_remote:
                        if hasattr(self, 'contributors'):
                            self.contributors.recover()
                        from .remote import maintain
                        maintain(self)
                        next_remote = time.monotonic() + 5
                    self._pool.tick(enabled(), self.blocked_by_observations)
                if time.monotonic() >= next_refill:
                    next_refill = time.monotonic() + 1
                    refill_cached(self)
                # Network work never holds the supervisor loop or its pause lock.
                if time.monotonic() >= next_maintenance and not (self._maintenance and self._maintenance.is_alive()):
                    next_maintenance = time.monotonic() + 1
                    from .remote import capacity
                    remote_only = self.blocked_by_observations
                    # Pausing stops the catalog/history scans as well as science
                    # dispatch. Storage maintenance below still releases space.
                    remote_archive = enabled() and (not remote_only or bool(capacity()))
                    # A foreground server reduction pauses its numerical pool,
                    # while a bounded archive pass can still feed other devices.
                    def maintain(remote_only=remote_only, remote_archive=remote_archive):
                        class Context:
                            def __getattr__(_, name): return getattr(self, name)
                            def __setattr__(_, name, value):
                                if name == 'stopping': object.__setattr__(_, name, value)
                                else: setattr(self, name, value)
                        context = Context()
                        context.stopping = stopping
                        try:
                            from .retention import maintain as maintain_evidence_cache
                            maintain_evidence_cache(context)
                            if not remote_archive:
                                return
                            if not remote_only:
                                self.drain_stages(stopping)
                            if not remote_only and not stopping.is_set():
                                # Every 5 s, not every 1 s: each pass reads every investigation
                                # record under the lock the worker pool and requests share.
                                if time.monotonic() >= getattr(self, '_investigations_due', 0):
                                    self._investigations_due = time.monotonic() + 5
                                    from .investigations import maintain as maintain_investigations
                                    maintain_investigations(context)
                                from .hunt import maintain as maintain_hunt
                                maintain_hunt(context)
                            if not stopping.is_set(): advance(context)
                            if not remote_only and not stopping.is_set() and time.monotonic() >= self._next_storage_reconciliation:
                                ledger.reconcile_storage()
                                self._next_storage_reconciliation = time.monotonic()+3600
                            if not remote_only and not stopping.is_set(): watch_new_data(context)
                        except Exception:
                            logging.exception('Discovery queue maintenance failed')
                        finally:
                            with self.lock:
                                if stopping.is_set() and self.thread is None and self._supervisor_lock:
                                    self._supervisor_lock.close(); self._supervisor_lock=None
                    self._maintenance = Thread(target=maintain, name='discovery-inventory', daemon=True)
                    self._maintenance.start()
            except Exception:
                logging.exception('Discovery supervisor failed')
        with self.lock:
            self._pool.stop()

    def _run(self, path: Path):
        with self.lock:
            job = json.loads(path.read_text())
            from .survey import enabled
            if job["state"] != "queued" or self.stopping.is_set() or ((job.get("shared") or job.get('operation') == 'investigate') and not enabled()):
                return
            if job.get("capacity_retry_at", 0) > time.time():
                return
            try:
                check_capacity(reserve=max(0, JOB_BYTES - disk_bytes([path.parent])))
            except CapacityError as exc:
                job.update(message=str(exc), pause_reason="storage", capacity_retry_at=time.time() + 300)
                atomic_json(path, job)
                return
            job.update(state="running", pause_reason=None, message="Starting TESS search", attempts=job.get("attempts", 0) + 1)
            atomic_json(path, job)
            for name in ("progress.json", "outcome.json"):
                (path.parent / name).unlink(missing_ok=True)
            env = {**os.environ, "EXOPLANET_WORLD_WORK_ROOT": str(root().parent.resolve()), "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"}
            self.current = (job["owner"], job["id"])
            try:
                with (path.parent / "process.log").open("w") as log:
                    self.process = subprocess.Popen([sys.executable, "-m", "app.discovery.process", str(path.parent.resolve())],
                                                    env=env, cwd=Path(__file__).resolve().parents[2], stdout=log, stderr=log, start_new_session=True)
            except OSError:
                self.process, self.current = None, None
                job.update(state="failed", message="The search process could not start. Retry or contact support with the search ID.")
                atomic_json(path, job)
                logging.exception("Could not launch discovery process")
                return
            process = self.process
        elapsed, paused = 0., False
        storage_blocked, next_capacity_check = False, 0.
        baseline_evidence = evidence_bytes() - disk_bytes([path.parent])
        capacity_exceeded = False
        last = time.monotonic()
        timed_out = False
        while process.poll() is None and not self.stopping.wait(.75):
            now = time.monotonic()
            elapsed += 0 if paused else now - last
            last = now
            with self.lock:
                if process.poll() is not None:
                    break
                observations_busy = bool(self.busy())
                self.blocked_by_observations = observations_busy
                from .survey import enabled
                inactive = (job.get("shared") or job.get('operation') == 'investigate') and not enabled()
                if now >= next_capacity_check:
                    import shutil
                    next_capacity_check = now + 5
                    used = disk_bytes([path.parent])
                    if used > JOB_BYTES:
                        capacity_exceeded = True
                        self._terminate()
                        break
                    storage_blocked = baseline_evidence + used >= EVIDENCE_BYTES or shutil.disk_usage(root()).free < FREE_BYTES
                busy = observations_busy or inactive or storage_blocked
                if busy != paused:
                    try:
                        if busy:
                            with ledger.writer_barrier(): os.killpg(process.pid,signal.SIGSTOP)
                        else:
                            os.killpg(process.pid,signal.SIGCONT)
                    except ProcessLookupError:
                        break
                    paused = busy
                    current = json.loads(path.read_text())
                    current.update(state="paused" if busy else "running", message="Waiting for storage space" if storage_blocked else "Paused" if inactive else "Paused while observations are processing" if busy else "Resuming TESS search", pause_reason="storage" if storage_blocked else "inactive" if inactive else "observations" if busy else None)
                    atomic_json(path, current)
                elif paused:
                    current = json.loads(path.read_text())
                    reason = "storage" if storage_blocked else "inactive" if inactive else "observations"
                    if current.get("pause_reason") != reason:
                        current.update(pause_reason=reason, message="Waiting for storage space" if storage_blocked else "Paused" if inactive else "Paused while observations are processing")
                        atomic_json(path, current)
                if elapsed > 1200:
                    self._terminate()
                    timed_out = True
        with self.lock:
            if self.stopping.is_set():
                self._terminate()
            self.process, self.current = None, None
            current = json.loads(path.read_text())
            if current["state"] == "cancelled":
                return
            outcome = path.parent / "outcome.json"
            if self.stopping.is_set():
                current.update(state="queued", message="Waiting to resume after server restart")
            elif outcome.exists():
                current.update(json.loads(outcome.read_text()), progress=100)
            elif current.get("operation") == "pixels":
                current.update(state="complete", message="Search complete", pixel_error="Pixel review could not finish. Try another sector or contact support.")
            else:
                current.update(state="failed", message="This search reached its storage budget. Completed evidence is retained. Contact support." if capacity_exceeded else "Search exceeded its compute budget. Try one sector or a narrower period range." if timed_out else "Search stopped unexpectedly. Completed targets are saved. Retry or contact support with the search ID.")
            atomic_json(path, current)
