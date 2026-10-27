"""Persistent, recyclable numerical workers with per-job leases and active budgets."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from queue import Empty, Queue
import signal
import subprocess
import sys
from threading import Thread
import time
from uuid import uuid4

from . import ledger
from .archive import atomic_json, root
from .limits import CapacityError, check_capacity, JOB_BYTES, FREE_BYTES, EVIDENCE_BYTES


def terminate(process):
    if process and process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGCONT)
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=2)
        except ProcessLookupError:
            pass


class Worker:
    def __init__(self):
        self.id = str(uuid4())
        self.process = None
        self.responses = Queue()
        self.job = None
        self.path = None
        self.paused = False
        self.elapsed = 0.
        self.last = time.monotonic()
        self.next_storage = 0.
        self.completed = 0
        self.storage_blocked = False

    def launch(self):
        env = {**os.environ, 'EXOPLANET_WORLD_WORK_ROOT': str(root().parent.resolve()),
               'EXORELAY_WORK_ROOT': str(root().parent.resolve()),
               'EXOPLANET_WORLD_DISCOVERY_PARENT_PID':str(os.getpid()), 'EXORELAY_DISCOVERY_PARENT_PID':str(os.getpid()),
               'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1', 'NUMEXPR_NUM_THREADS': '1'}
        self.responses = Queue()
        self.process = subprocess.Popen([sys.executable, '-m', 'app.discovery.runtime'],
            cwd=Path(__file__).resolve().parents[2], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1, start_new_session=True)
        process, responses = self.process, self.responses
        def receive():
            try:
                for line in process.stdout:
                    try: responses.put(json.loads(line))
                    except ValueError: logging.warning('Invalid discovery worker response')
            finally:
                responses.put({'worker_exited': True})
        Thread(target=receive, name='discovery-worker-output', daemon=True).start()

    def assign(self, row):
        path, job = Path(row['path']), row['data']
        used = ledger.sync_files(path.parent)
        check_capacity(max(0, JOB_BYTES-used), job_id=job['id'])
        if not self.process or self.process.poll() is not None: self.launch()
        self.job, self.path = job, path
        self.elapsed, self.paused, self.last = 0., False, time.monotonic()
        self.next_storage, self.storage_blocked = 0., False
        for name in ('progress.json','outcome.json'): (path.parent / name).unlink(missing_ok=True)
        job.update(state='running', pause_reason=None, message='Starting '+job.get('operation','search'), attempts=job.get('attempts',0)+1, worker_id=self.id, queue_wait_seconds=max(0,time.time()-job.get('created_at',time.time())))
        atomic_json(path, job)
        self.process.stdin.write(json.dumps({'directory': str(path.parent.resolve()), 'job': job['id']})+'\n')
        self.process.stdin.flush()

    def close(self):
        terminate(self.process)
        if self.process:
            for stream in (self.process.stdin, self.process.stdout):
                if stream:
                    try: stream.close()
                    except OSError: pass
        self.process = None


class WorkerPool:
    def __init__(self, manager):
        self.manager = manager
        self.workers = [Worker() for _ in range(manager.worker_count)]
        self.max_jobs = max(1, int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_RECYCLE_JOBS',os.environ.get('EXORELAY_DISCOVERY_RECYCLE_JOBS','16'))))
        self.timeout = max(1., float(os.environ.get('EXOPLANET_WORLD_DISCOVERY_TIMEOUT_SECONDS',os.environ.get('EXORELAY_DISCOVERY_TIMEOUT_SECONDS','1200'))))
        self.max_rss = max(128 * 1024**2, int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_RECYCLE_RSS_BYTES',os.environ.get('EXORELAY_DISCOVERY_RECYCLE_RSS_BYTES',str(2500 * 1024**2)))))

    def _finish(self, worker, reason=None, stopping=False, response=None):
        path, job = worker.path, worker.job
        if not job: return
        current = json.loads(path.read_text())
        ledger.sync_files(path.parent)
        ledger.release(job['id'])
        if current['state'] != 'cancelled':
            if stopping:
                current.update(state='queued', message='Waiting to resume after server restart', pause_reason=None)
            elif reason:
                current.update(state='failed', message=reason, pause_reason=None)
            elif (path.parent / 'outcome.json').exists():
                current.update(json.loads((path.parent / 'outcome.json').read_text()), progress=100, pause_reason=None)
            else:
                current.update(state='failed', message='Search stopped unexpectedly. Completed targets are saved.', pause_reason=None)
            current.update(completed_at=time.time(), active_seconds=worker.elapsed)
            atomic_json(path, current)
        worker.job, worker.path = None, None
        worker.completed += 1
        if reason or stopping or worker.completed >= self.max_jobs or (response or {}).get('rss_bytes',0) > self.max_rss:
            worker.close(); worker.completed = 0
        if not stopping:
            try: self.manager.completed_stages(current)
            except (CapacityError, ValueError, OSError): logging.exception('Downstream discovery stage will retry during reconciliation')

    def tick(self, shared_enabled, observations_busy):
        import shutil
        now = time.monotonic()
        for worker in self.workers:
            if not worker.job: continue
            worker.elapsed += 0 if worker.paused else now-worker.last
            worker.last = now
            response = None
            try: response = worker.responses.get_nowait()
            except Empty: pass
            if response and response.get('job') == worker.job['id']:
                self._finish(worker, response=response); continue
            if worker.process.poll() is not None or (response or {}).get('worker_exited'):
                self._finish(worker, reason='The numerical worker exited. Completed evidence is retained.'); continue
            if now >= worker.next_storage:
                worker.next_storage = now+5
                used = ledger.sync_files(worker.path.parent)
                ledger.heartbeat(worker.job['id'], worker.id)
                if used > JOB_BYTES:
                    worker.close(); self._finish(worker, reason='This search reached its storage budget. Completed evidence is retained.'); continue
                worker.storage_blocked = ledger.evidence_bytes() > EVIDENCE_BYTES or shutil.disk_usage(root()).free < FREE_BYTES
            inactive = (bool(worker.job.get('shared')) or worker.job.get('operation') == 'investigate') and not shared_enabled
            paused = observations_busy or inactive or worker.storage_blocked
            reason = 'storage' if worker.storage_blocked else 'inactive' if inactive else 'observations' if observations_busy else None
            if paused != worker.paused:
                try:
                    if paused:
                        with ledger.writer_barrier(): os.killpg(worker.process.pid,signal.SIGSTOP)
                    else:
                        os.killpg(worker.process.pid,signal.SIGCONT)
                except ProcessLookupError: continue
                worker.paused = paused
            current = json.loads(worker.path.read_text())
            if current.get('pause_reason') != reason or current['state'] != ('paused' if paused else 'running'):
                current.update(state='paused' if paused else 'running', pause_reason=reason,
                    message='Waiting for storage space' if reason == 'storage' else 'Paused' if reason == 'inactive' else 'Paused while observations are processing' if paused else 'Resuming numerical work')
                atomic_json(worker.path, current)
            if worker.elapsed > self.timeout:
                worker.close(); self._finish(worker, reason='Search exceeded its active compute budget. Completed evidence is retained.')
        if not observations_busy and not self.manager.stopping.is_set():
            grace = None
            for worker in self.workers:
                if worker.job: continue
                if grace is None:
                    from .remote import capacity
                    grace = ledger.LOCAL_GRACE_SECONDS if capacity() else 0  # no helper connected: run rebuilds now
                row = ledger.claim(worker.id, shared_enabled, local_grace=grace)
                if not row: break
                try: worker.assign(row)
                except CapacityError as exc:
                    ledger.release(row['id'])
                    job = row['data']; job.update(message=str(exc), pause_reason='storage', capacity_retry_at=time.time()+300)
                    atomic_json(Path(row['path']), job)
                except (OSError, BrokenPipeError):
                    ledger.release(row['id']); worker.close()
                    if worker.job: self._finish(worker, reason='The numerical worker could not start.')
                    else:
                        job = row['data']; job.update(state='failed', message='The numerical worker could not start.')
                        atomic_json(Path(row['path']), job)
                    logging.exception('Unable to dispatch discovery worker')
        active = [worker for worker in self.workers if worker.job]
        self.manager.current = (active[0].job['owner'],active[0].job['id']) if active else None

    def cancel(self, job_id):
        for worker in self.workers:
            if worker.job and worker.job['id'] == job_id:
                worker.close()
                # The caller writes the final cancellation while holding the lock.
                ledger.sync_files(worker.path.parent); ledger.release(job_id)
                worker.job, worker.path = None, None

    def stop(self):
        for worker in self.workers:
            worker.close()
            if worker.job: self._finish(worker, stopping=True)
        self.manager.current = None
