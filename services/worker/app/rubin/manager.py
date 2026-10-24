"""One bounded, low-priority Rubin process, isolated from public compute."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
from uuid import UUID, uuid4

from .adapter import RubinError
from .experiment import freeze
from .models import ExperimentConfig
from .storage import atomic_json, now, read_json

ACTIVE = {"queued", "running", "waiting", "paused"}


class RubinManager:
    def __init__(self, observations_busy=lambda: False, *, root=None):
        self.root = Path(root) if root else Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT",
                         os.environ.get("EXORELAY_WORK_ROOT", "/work"))) / "rubin"
        self.observations_busy = observations_busy
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.thread, self.process, self.current, self.lease = None, None, None, None
        self.suspended = False

    def directory(self, owner, job=None):
        owner = str(UUID(str(owner)))
        path = self.root / owner
        return path / "jobs" / str(UUID(str(job))) if job else path

    def status(self, owner):
        allowed = str(owner) == os.environ.get("EXOPLANET_WORLD_RUBIN_OWNER", "")
        token = bool(os.environ.get("RSP_TOKEN"))
        return {"ready": self.thread is not None and self.thread.is_alive(), "authenticated_access": allowed and token,
                "credential_state": "configured" if allowed and token else "awaiting_operator_configuration",
                "execution": "Private server process; one job at a time; pauses for observation reductions",
                "limits": {"max_targets": 50, "max_jobs": 20, "max_injections_per_host": 8,
                           "max_runtime_seconds": 7200, "max_cache_bytes": 5 * 1024**3},
                "local_command": "python scripts/rubin.py smoke",
                "data_source": "Rubin DP2 ForcedSource + Visit, through the documented RSP TAP API"}

    def jobs(self, owner):
        paths = sorted((self.directory(owner) / "jobs").glob("*/job.json"))
        return sorted([self.get(owner, p.parent.name, detail=False) for p in paths], key=lambda j: j["created_at"], reverse=True)

    def get(self, owner, job, *, detail=True):
        directory = self.directory(owner, job)
        record = read_json(directory / "job.json")
        if not record:
            raise RubinError("Rubin experiment not found")
        result = {**record, "progress": read_json(directory / "progress.json"), "freeze": read_json(directory / "freeze.json")}
        if detail:
            result.update(config=read_json(directory / "config.json"), report=read_json(directory / "report.json"))
        return result

    def _update(self, directory, **changes):
        record = read_json(directory / "job.json", {})
        record.update(changes, updated_at=now())
        atomic_json(directory / "job.json", record)

    def create(self, owner, config: ExperimentConfig):
        with self.lock:
            if not self.status(owner)["ready"]:
                raise RubinError("Rubin worker is starting; retry in a moment")
            if config.mode != "demo" and not self.status(owner)["authenticated_access"]:
                raise RubinError("Real Rubin access is not configured for this account; use the local CLI when your token arrives")
            if len(config.targets) > 50 or config.injections_per_host > 8 or config.max_runtime_seconds > 7200:
                raise RubinError("This experiment exceeds server limits; run the larger roster locally")
            if config.search.max_trials > 5_000_000 or config.max_query_rows > 20000:
                raise RubinError("This search exceeds server query or grid limits; run it locally")
            jobs = self.jobs(owner)
            if len(jobs) >= 20 or sum(j["state"] in ACTIVE for j in jobs) >= 2:
                raise RubinError("Keep at most two pending experiments and twenty saved experiments per account")
            pending = [p for p in self.root.glob("*/jobs/*/job.json") if read_json(p, {}).get("state") in ACTIVE]
            if len(pending) >= 10:
                raise RubinError("The private Rubin queue is full; retry later")
            if shutil.disk_usage(self.root).free < 2 * 1024**3:
                raise RubinError("The worker needs more free storage before starting Rubin work")
            job = str(uuid4())
            directory = self.directory(owner, job)
            config = config.model_copy(deep=True)
            atomic_json(directory / "config.json", config.model_dump())
            atomic_json(directory / "job.json", {"id": job, "mode": config.mode, "split": config.split,
                        "state": "queued", "created_at": now(), "updated_at": now(), "message": "Queued for private processing"})
            return self.get(owner, job)

    def action(self, owner, job, action):
        with self.lock:
            directory = self.directory(owner, job)
            record = self.get(owner, job)
            if action == "freeze":
                if record["state"] != "complete":
                    raise RubinError("Finish the experiment before freezing its policy")
                freeze(directory, self.directory(owner) / "plans")
            elif action in {"pause", "cancel"}:
                if record["state"] not in ACTIVE:
                    raise RubinError("This experiment is no longer active")
                self._update(directory, state="paused" if action == "pause" else "cancelled",
                             message="Paused by you" if action == "pause" else "Stopped; completed cases are saved")
                if action == "cancel" and directory == self.current:
                    self._terminate()
            elif action in {"resume", "retry"}:
                partial = action == "retry" and (record.get("report") or {}).get("status") == "complete_with_failures"
                if record["state"] not in {"paused", "failed", "cancelled"} and not partial:
                    raise RubinError("Only a paused, stopped or failed experiment can resume")
                if action == "retry":
                    for path in (directory / "cases").glob("*.json"):
                        if read_json(path, {}).get("state") == "failed":
                            path.unlink()
                (directory / "error.json").unlink(missing_ok=True)
                self._update(directory, state="queued", message="Resuming saved experiment")
            else:
                raise RubinError("Unknown experiment action")
            return self.get(owner, job)

    def delete(self, owner, job):
        with self.lock:
            directory = self.directory(owner, job)
            self.get(owner, job)
            if directory == self.current:
                self._terminate()
            shutil.rmtree(directory)
            return {"deleted": True}

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            lease = (self.root / ".supervisor.lock").open("a")
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                lease.close()
                return
            self.lease = lease
            for path in self.root.glob("*/jobs/*/job.json"):
                if read_json(path, {}).get("state") in {"running", "waiting"}:
                    self._update(path.parent, state="queued", message="Resuming after worker restart")
            self.stopping.clear()
            self.thread = threading.Thread(target=self._loop, name="rubin-private", daemon=True)
            self.thread.start()

    def stop(self):
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=10)
        with self.lock:
            if self.current:
                state = read_json(self.current / "job.json", {}).get("state")
                if state in {"running", "waiting"}:
                    self._update(self.current, state="queued", message="Saved for worker restart")
            self._terminate()
            if self.lease:
                self.lease.close()
                self.lease = None

    def _terminate(self):
        if self.process and self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGCONT)
            os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=2)
        self.process, self.current, self.suspended = None, None, False

    def _loop(self):
        while not self.stopping.wait(1):
            try:
                with self.lock:
                    self._tick()
            except Exception:
                # A malformed record must not take down reductions or leak secrets
                # through raw exception text. The job remains inspectable/retryable.
                with self.lock:
                    if self.current:
                        self._update(self.current, state="failed", message="Private experiment supervisor failed; retry the saved work")
                    self._terminate()

    def _tick(self):
        if self.process:
            directory = self.current
            state = read_json(directory / "job.json", {}).get("state")
            if self.process.poll() is not None:
                report = read_json(directory / "report.json")
                error = read_json(directory / "error.json", {})
                success = self.process.returncode == 0 and report is not None
                self._update(directory, state="complete" if success else "failed",
                             message=("Completed with some failed cases" if report and report["status"] == "complete_with_failures" else "Experiment complete")
                             if success else error.get("message", "Process stopped unexpectedly; resume its saved cases"))
                self.process, self.current, self.suspended = None, None, False
                return
            pause = state == "paused" or self.observations_busy()
            if pause != self.suspended:
                if pause:
                    self.pause_started = time.monotonic()
                else:
                    self.paused_seconds += time.monotonic() - self.pause_started
                    atomic_json(directory / "clock.json", {"paused_seconds": self.paused_seconds})
                os.killpg(self.process.pid, signal.SIGSTOP if pause else signal.SIGCONT)
                self.suspended = pause
            if state != "paused":
                desired = "waiting" if pause else "running"
                if desired != state:
                    self._update(directory, state=desired, message="Waiting for observation reductions" if pause else "Processing private Rubin experiment")
            if time.monotonic() - self.last_storage_check >= 10:
                self.last_storage_check = time.monotonic()
                owner_root = directory.parents[1]
                used = sum(p.stat().st_size for p in owner_root.rglob("*") if p.is_file() and not p.is_symlink())
                if used > 5 * 1024**3 or shutil.disk_usage(self.root).free < 1024**3:
                    self._update(directory, state="failed", message="Private storage limit reached; export and remove older experiments")
                    self._terminate()
                    return
                active_seconds = time.monotonic() - self.process_started - self.paused_seconds - (
                    time.monotonic() - self.pause_started if self.suspended else 0)
                rss_path = Path(f"/proc/{self.process.pid}/status")
                rss = 0
                if rss_path.exists():
                    rss = next((int(line.split()[1]) * 1024 for line in rss_path.read_text().splitlines() if line.startswith("VmRSS:")), 0)
                if active_seconds > self.runtime_limit + 90 or rss > 2 * 1024**3:
                    self._update(directory, state="failed", message="Experiment resource limit reached; saved cases can be resumed")
                    self._terminate()
            return
        if self.observations_busy():
            return
        queued = sorted([p for p in self.root.glob("*/jobs/*/job.json") if read_json(p, {}).get("state") == "queued"],
                        key=lambda p: read_json(p)["created_at"])
        if not queued:
            return
        directory = queued[0].parent
        owner_root = directory.parents[1]
        config = ExperimentConfig.model_validate(read_json(directory / "config.json"))
        if config.mode != "demo" and not self.status(owner_root.name)["authenticated_access"]:
            self._update(directory, state="failed", message="RSP access is not configured for this owner")
            return
        env = dict(os.environ)
        env.update({name: "1" for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")})
        if config.mode == "demo":
            env.pop("RSP_TOKEN", None)
        atomic_json(directory / "clock.json", {"paused_seconds": 0})
        self.process = subprocess.Popen([sys.executable, "-m", "app.rubin.runtime", str(directory),
                                         str(owner_root / "cache"), str(owner_root / "plans")],
                                        cwd=Path(__file__).resolve().parents[2], env=env,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        start_new_session=True)
        self.current, self.suspended, self.last_storage_check = directory, False, time.monotonic()
        self.process_started, self.paused_seconds, self.pause_started = time.monotonic(), 0, 0
        self.runtime_limit = config.max_runtime_seconds
        self._update(directory, state="running", message="Processing private Rubin experiment")
