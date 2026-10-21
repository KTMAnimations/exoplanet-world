from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event, RLock, Thread
import time
from uuid import UUID, uuid4

from .archive import atomic_json, root, trim_cache

ACTIVE = {"queued", "running", "paused"}


def identifier(value):
    return str(UUID(str(value)))


class DiscoveryManager:
    """File-backed private queue, a single low-priority process, no changes to reduction databases."""
    def __init__(self, reductions_busy=lambda: False):
        self.lock = RLock()
        self.stopping = Event()
        self.busy = reductions_busy
        self.thread = None
        self.process = None
        self.current = None
        self.blocked_by_observations = False

    def directory(self, owner, job):
        return root() / "jobs" / identifier(owner) / identifier(job)

    def read(self, owner, job):
        path = self.directory(owner, job) / "job.json"
        if not path.exists():
            raise FileNotFoundError("Search not found.")
        return json.loads(path.read_text())

    def all_jobs(self):
        return sorted((root() / "jobs").glob("*/*/job.json"), key=lambda p: p.stat().st_mtime)

    def start(self):
        with self.lock:
            if self.thread is not None:
                return
            for path in self.all_jobs():
                job = json.loads(path.read_text())
                if job["state"] in ACTIVE:
                    job.update(state="queued", message="Resuming after server restart")
                    atomic_json(path, job)
            self.stopping.clear()
            self.thread = Thread(target=self._loop, name="tess-discovery", daemon=True)
            self.thread.start()

    def stop(self):
        self.stopping.set()
        with self.lock:
            self._terminate()
        if self.thread:
            self.thread.join(timeout=8)
        self.thread = None

    def list(self, owner):
        owner = identifier(owner)
        with self.lock:
            return sorted([self.status(owner, path.parent.name, detail=False) for path in (root() / "jobs" / owner).glob("*/job.json")], key=lambda j: j["created_at"], reverse=True)

    def create(self, owner, request):
        with self.lock:
            jobs = self.list(owner)
            active = [j for j in jobs if j["state"] in ACTIVE]
            if active:
                # Repeated clicks/network retries return the existing identical request.
                if all(active[0].get(k) == v for k, v in request.items()):
                    return active[0]
                raise ValueError("Finish or cancel your current discovery search first.")
            if not request.get("survey") and sum(j["created_at"] > time.time() - 3600 and not j.get("survey") for j in jobs) >= 12:
                raise ValueError("Discovery allows 12 searches per account per hour. Continue reviewing your saved results.")
            if sum(json.loads(p.read_text())["state"] in ACTIVE for p in self.all_jobs()) >= 12:
                raise ValueError("The discovery queue is full. Try again shortly.")
            if not request.get("survey") and sum(not j.get("survey") for j in jobs) >= 200:
                raise ValueError("Your discovery library is full. Export and delete an old search first.")
            trim_cache()
            if sum(p.stat().st_size for p in (root() / "jobs").rglob("*") if p.is_file()) > 2 * 1024**3:
                raise ValueError("Discovery storage is full. Export and delete older searches, or contact support.")
            job = {**request, "id": str(uuid4()), "owner": identifier(owner), "state": "queued", "message": "Queued", "progress": 0,
                   "created_at": time.time(), "saved": {}, "operation": "search", "attempts": 0}
            atomic_json(self.directory(owner, job["id"]) / "job.json", job)
            return job

    def status(self, owner, job_id, detail=True):
        with self.lock:
            job = self.read(owner, job_id)
            directory = self.directory(owner, job_id)
            if job["state"] == "running" and (directory / "progress.json").exists():
                job.update(json.loads((directory / "progress.json").read_text()))
            if detail:
                job["results"] = [json.loads(p.read_text()) for p in sorted(directory.glob("result-*.json"))]
                job["pixels"] = [json.loads(p.read_text()) | {"tic": p.name.split("-")[1]} for p in sorted(directory.glob("pixels-*.json"))]
            return {k: v for k, v in job.items() if k != "owner"}

    def save(self, owner, job_id, tic, rank, disposition, notes):
        with self.lock:
            job = self.read(owner, job_id)
            result_path = self.directory(owner, job_id) / f"result-{tic}.json"
            if not result_path.exists() or rank not in [c["rank"] for c in json.loads(result_path.read_text())["candidates"]]:
                raise ValueError("Candidate not found.")
            job.setdefault("saved", {})[f"{tic}:{rank}"] = {"disposition": disposition, "notes": notes, "updated_at": time.time()}
            atomic_json(self.directory(owner, job_id) / "job.json", job)
            from .survey import sync_review
            sync_review(self, owner, job)
            return self.status(owner, job_id)

    def pixels(self, owner, job_id, tic, rank, sector):
        with self.lock:
            job = self.read(owner, job_id)
            directory = self.directory(owner, job_id)
            if (directory / f"pixels-{tic}-{rank}-{sector}.json").exists():
                return self.status(owner, job_id)
            if any(j["state"] in ACTIVE for j in self.list(owner)):
                raise ValueError("Finish or cancel your current search before requesting pixels.")
            result = directory / f"result-{tic}.json"
            if not result.exists():
                raise ValueError("Screen this target first.")
            payload = json.loads(result.read_text())
            if rank not in [c["rank"] for c in payload["candidates"]] or sector not in [p["sector"] for p in payload["products"]]:
                raise ValueError("Candidate or sector not found.")
            if sum(json.loads(p.read_text())["state"] in ACTIVE for p in self.all_jobs()) >= 12:
                raise ValueError("The discovery queue is full. Try again shortly.")
            if time.time() - job.get("last_pixel_request", 0) < 60:
                raise ValueError("Wait a minute before requesting another pixel cutout.")
            job.update(state="queued", message="Queued for TESScut", operation="pixels", pixel_request=[tic, rank, sector], progress=0,
                       attempts=0, last_pixel_request=time.time())
            job.pop("pixel_error", None)
            (directory / "outcome.json").unlink(missing_ok=True)
            atomic_json(directory / "job.json", job)
            return self.status(owner, job_id)

    def cancel(self, owner, job_id):
        with self.lock:
            job = self.read(owner, job_id)
            if job["state"] in ACTIVE:
                if self.current == (identifier(owner), identifier(job_id)):
                    self._terminate()
                job.update(state="cancelled", message="Search cancelled; completed targets are saved")
                atomic_json(self.directory(owner, job_id) / "job.json", job)
            return self.status(owner, job_id)

    def delete(self, owner, job_id):
        import shutil
        with self.lock:
            job = self.read(owner, job_id)
            if job["state"] in ACTIVE:
                raise ValueError("Cancel this search before deleting it.")
            shutil.rmtree(self.directory(owner, job_id))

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

    def _loop(self):
        while not self.stopping.wait(.75):
            try:
                self.blocked_by_observations = bool(self.busy())
                if self.blocked_by_observations:
                    continue
                with self.lock:
                    selected = next((p for p in self.all_jobs() if json.loads(p.read_text())["state"] == "queued"), None)
                if selected:
                    self._run(selected)
                else:
                    from .survey import advance, watch_new_data
                    watch_new_data(self)
                    advance(self)
            except Exception:
                logging.exception("Discovery queue maintenance failed")

    def _run(self, path: Path):
        with self.lock:
            job = json.loads(path.read_text())
            if job["state"] != "queued" or self.stopping.is_set():
                return
            job.update(state="running", message="Starting TESS search", attempts=job.get("attempts", 0) + 1)
            atomic_json(path, job)
            for name in ("progress.json", "outcome.json"):
                (path.parent / name).unlink(missing_ok=True)
            env = {**os.environ, "EXORELAY_WORK_ROOT": str(root().parent.resolve()), "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"}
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
        last = time.monotonic()
        timed_out = False
        while process.poll() is None and not self.stopping.wait(.75):
            now = time.monotonic()
            elapsed += 0 if paused else now - last
            last = now
            with self.lock:
                if process.poll() is not None:
                    break
                busy = bool(self.busy())
                self.blocked_by_observations = busy
                if busy != paused:
                    try:
                        os.killpg(process.pid, signal.SIGSTOP if busy else signal.SIGCONT)
                    except ProcessLookupError:
                        break
                    paused = busy
                    current = json.loads(path.read_text())
                    current.update(state="paused" if busy else "running", message="Paused while observations are processing" if busy else "Resuming TESS search")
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
                current.update(state="failed", message="Search exceeded its compute budget. Try one sector or a narrower period range." if timed_out else "Search stopped unexpectedly. Completed targets are saved. Retry or contact support with the search ID.")
            atomic_json(path, current)
