"""Bounded native Moons workers, fenced by the shared coordinator.

One coordinator heartbeats all slots independently of input transfers and fits.
Each numerical child uses one CPU. Only the dedicated Moons scratch/cache
directories are cleaned; accepted evidence lives in the website's ledger.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Event, RLock, Thread
import time
from uuid import uuid4

from .cloud import CloudError, read_json, write_json
from . import discovery_resources as resources

MIB = 1024 ** 2
GIB = 1024 ** 3
BASE = '/api/local/moons'


class Interrupted(Exception):
    pass


class Task:
    def __init__(self, owner, assignment):
        self.owner, self.assignment = owner, assignment
        self.stop = Event()
        self.done = Event()
        self.process = None
        self.progress = None
        self.count = None
        self.message = 'Loading light curves'
        self.evaluations = None
        self.started_at = self.updated_at = time.time() * 1000
        self.input_label = 'light curve'
        self.path = owner.scratch / assignment['id']
        self.path.mkdir(parents=True, exist_ok=True)
        self.thread = Thread(target=self.run, name='moons-' + assignment['id'][:8], daemon=True)
        self.revision = (assignment.get('checkpoint') or {}).get('revision', 0)
        self.checksum = None
        self.pending_checkpoint = None
        self.pins = []
        self.last_pin = 0.
        self.error = ''

    def update_progress(self, message, progress=None, count=None, evaluations=None):
        previous = (self.message, self.progress, self.count, self.evaluations)
        current = (message, progress, count, evaluations)
        if current != previous:
            self.updated_at = time.time() * 1000
        self.message, self.progress, self.count, self.evaluations = current

    def alive(self):
        if self.stop.is_set() or self.owner.stop_event.is_set():
            raise Interrupted()

    def renew_inputs(self):
        if time.monotonic() - self.last_pin >= 20:
            for renew in self.pins:
                renew()
            self.last_pin = time.monotonic()

    def endpoint(self, suffix):
        return BASE + '/tasks/' + self.assignment['id'] + '/' + suffix

    def fence(self):
        return {'instance': self.owner.instance, 'attempt': self.assignment['attempt']}

    def send_checkpoint(self):
        checkpoint = self.pending_checkpoint or read_json(self.path / 'checkpoint.json')
        if not checkpoint or checkpoint.get('task') != self.assignment['id']:
            return
        digest = hashlib.sha256(json.dumps(checkpoint, sort_keys=True).encode()).hexdigest()
        if digest == self.checksum:
            return
        self.pending_checkpoint = checkpoint
        self.owner.cloud.request('POST', self.endpoint('checkpoint'), json={**self.fence(),
            'revision': self.revision + 1, 'data': checkpoint})
        self.revision += 1
        self.checksum = digest
        self.pending_checkpoint = None

    @contextmanager
    def input_stream(self, identifier, headers, reservation):
        deadline = time.monotonic() + 600
        while True:
            self.alive()
            self.renew_inputs()
            self.owner.cache.renew(reservation)
            with self.owner.cloud.stream(self.endpoint('inputs/' + identifier), headers=headers,
                    params={**self.fence(), 'prepare': 'async'}) as response:
                if response.status_code != 202:
                    yield response
                    return
            self.update_progress(f'Waiting for archive {self.input_label}…')
            if time.monotonic() > deadline:
                raise CloudError('The archive is taking too long. Retrying this light curve.')
            if self.stop.wait(2):
                raise Interrupted()

    def chunks(self, identifier, expected, reservation):
        """Keep the same cache reservation across short transport interruptions."""
        offset = 0
        for attempt in range(5):
            self.alive()
            self.renew_inputs()
            try:
                headers = {'Range': f'bytes={offset}-', 'If-Range': '"' + expected + '"'} if offset else {}
                with self.input_stream(identifier, headers, reservation) as response:
                    if response.headers.get('x-moons-sha256') != expected:
                        raise ValueError('The light-curve checksum changed during transfer.')
                    if offset and (response.status_code != 206 or
                            not response.headers.get('content-range', '').startswith(f'bytes {offset}-')):
                        raise ValueError('The server could not resume this exact input.')
                    total=offset+int(response.headers.get('content-length',0))
                    for chunk in response.iter_bytes(128 * 1024):
                        self.alive()
                        self.renew_inputs()
                        offset += len(chunk)
                        self.update_progress(f'Downloading {self.input_label}', 100*offset/total if total else None,
                                             {'completed': offset, 'total': total, 'unit': 'bytes'})
                        yield chunk
                    return
            except CloudError as error:
                if error.status in (401, 403, 409, 422) or attempt == 4:
                    raise
                if self.stop.wait(min(2 ** attempt, 10)):
                    raise Interrupted()

    def inputs(self, stack):
        paths, used = {}, 0
        inputs=self.assignment['specification']['inputs']
        for index,identifier in enumerate(inputs):
            self.input_label = f'light curve {index+1}/{len(inputs)}'
            self.update_progress(f'Loading {self.input_label}')
            while True:
                self.alive()
                self.renew_inputs()
                reservation = self.owner.cache.reserve(identifier, 16 * MIB)
                if reservation['state'] == 'waiting':
                    self.stop.wait(1)
                    continue
                if reservation['state'] == 'download':
                    try:
                        # Obtain immutable checksum/size before streaming. The
                        # first request fetches only one byte and releases its pin.
                        with self.input_stream(identifier, {'Range': 'bytes=0-0'}, reservation) as response:
                            checksum = response.headers.get('x-moons-sha256', '')
                            if not re.fullmatch(r'[a-f0-9]{64}', checksum):
                                raise ValueError('Missing light-curve integrity metadata.')
                        self.owner.cache.install(reservation, self.chunks(identifier, checksum, reservation), expected_sha256=checksum)
                    except BaseException:
                        self.owner.cache.abandon(reservation)
                        raise
                try:
                    _, metadata, renew = stack.enter_context(self.owner.cache.open(identifier))
                except FileNotFoundError:
                    continue  # Another slot trimmed it before we acquired a pin.
                self.pins.append(renew)
                used += metadata['bytes']
                if used > self.assignment['input_bytes']:
                    raise ValueError('Assigned inputs exceed this task’s disk allowance.')
                paths[identifier] = str(self.owner.cache.path(identifier))
                break
        return paths

    def terminate(self):
        process = self.process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)

    def run(self):
        accepted = False
        try:
            with ExitStack() as stack:
                result = read_json(self.path / 'result.json')
                if not result:
                    paths = self.inputs(stack)
                    context = {}
                    dependencies = self.assignment['specification']['dependencies']
                    for index, parent in enumerate(dependencies):
                        self.alive()
                        self.renew_inputs()
                        self.update_progress('Loading previous results', 100*index/len(dependencies),
                                             {'completed': index, 'total': len(dependencies), 'unit': 'results'})
                        context[parent] = self.owner.cloud.request('GET', self.endpoint('context/' + parent), params=self.fence())
                        self.update_progress('Loading previous results', 100*(index+1)/len(dependencies),
                                             {'completed': index+1, 'total': len(dependencies), 'unit': 'results'})
                    if sum(len(json.dumps(value, separators=(',', ':')).encode()) for value in context.values()) > 64*MIB:
                        raise ValueError('This task needs a larger prerequisite allowance; its inputs and saved science remain on the website.')
                    self.alive()
                    # Server checkpoint is authoritative. A prior local child
                    # can be at most two seconds ahead of its last saved cursor.
                    checkpoint = (self.assignment.get('checkpoint') or {}).get('data')
                    for name in ('progress.json', 'checkpoint.json', 'failure.json'):
                        (self.path / name).unlink(missing_ok=True)
                    write_json(self.path / 'job.json', {'specification': self.assignment['specification'],
                               'paths': paths, 'context': context, 'checkpoint': checkpoint})
                    del context, paths
                    env = {**os.environ, 'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1',
                           'MKL_NUM_THREADS': '1', 'NUMBA_NUM_THREADS': '1',
                           'PYTHONPATH': os.pathsep.join(sys.path)}
                    with (self.path / 'worker.log').open('w') as output:
                        self.process = subprocess.Popen([sys.executable, '-m', 'local_runner.moons_worker', str(self.path / 'job.json')],
                            env=env, stdout=output, stderr=output)
                    self.update_progress('Preparing analysis')
                    last_save = 0.
                    while self.process.poll() is None:
                        self.alive()
                        update = read_json(self.path / 'progress.json', {})
                        value=update.get('progress')
                        self.update_progress(str(update.get('message') or self.message)[:200],
                            max(0.,min(100.,float(value))) if isinstance(value,(int,float)) else None,
                            {key:update[key] for key in ('completed','total','unit')} if update.get('total',0)>0 else None,
                            update.get('evaluations'))
                        rss = resources.process_rss_bytes(self.process.pid)
                        if rss and rss > self.owner.memory_per_worker:
                            raise ValueError('This fit reached this computer’s RAM budget. Its progress is saved for a larger computer.'
                                if self.owner.automatic else 'This fit reached the configured RAM limit. Use automatic resources to resume.')
                        if time.monotonic() - last_save >= 3:
                            try:
                                self.send_checkpoint()
                            except CloudError as error:
                                if error.status in (401, 403, 409, 422):
                                    raise
                            self.renew_inputs()
                            last_save = time.monotonic()
                        self.stop.wait(.25)
                    result = read_json(self.path / 'result.json')
                    if not result:
                        raise ValueError(read_json(self.path / 'failure.json', {}).get('error', 'Analysis stopped. Retrying…'))
                self.alive()
                self.update_progress('Uploading result')
                # Save the final cursor before publishing so a lost result
                # response does not require repeating a completed fit.
                self.send_checkpoint()
                while True:
                    self.alive()
                    try:
                        receipt = self.owner.cloud.request('POST', self.endpoint('results'),
                            json={**self.fence(), 'result': result})
                        self.owner.submitted = receipt.get('submitted', self.owner.submitted)
                        self.owner.error = ''
                        accepted = True
                        break
                    except CloudError as error:
                        if error.status in (401, 403, 409, 422):
                            raise
                        self.error = str(error)
                        self.stop.wait(3)
        except Interrupted:
            pass
        except Exception as error:
            self.error = str(error)[:500]
            self.owner.error = self.error
        finally:
            self.terminate()
            if not accepted:
                try:
                    self.send_checkpoint()
                except (CloudError, OSError, ValueError):
                    pass
                try:
                    self.owner.cloud.request('POST', self.endpoint('release'), json={**self.fence(),
                        'error': self.error, 'retry_after': 60 if self.error else 0})
                except (CloudError, OSError):
                    pass
            if accepted:
                shutil.rmtree(self.path)
            else:
                # Keep only a bounded completed result for an exact retry.
                for name in ('job.json', 'worker.log', 'failure.json', 'progress.json', 'checkpoint.json'):
                    (self.path / name).unlink(missing_ok=True)
                if not (self.path / 'result.json').exists():
                    self.path.rmdir()
            self.done.set()


class MoonsPool:
    def __init__(self, cloud, root, busy=lambda: False, reserve=lambda count: None):
        from app.moons.store import Store
        from app.moons.cache import Cache
        from app.moons.engine import science_identity
        self.cloud, self.root, self.busy, self.reserve = cloud, Path(root), busy, reserve
        self.path = self.root / 'private/moons.json'
        self.saved = read_json(self.path, {})
        self.instance, self.sequence = str(uuid4()), 0
        self.science = science_identity()
        self.max_workers = min(8, resources.cpu_count())
        total = resources.memory()[0] or 4 * GIB
        self.headroom = max(2 * GIB, total // 10)
        self.max_memory = max(256 * MIB, min(64 * GIB, total - self.headroom))
        self.automatic = self.saved.get('automatic', True) is not False
        self.workers = max(1, min(self.max_workers, int(self.saved.get('workers', 1))))
        choices = [256*MIB,512*MIB,GIB,2*GIB,4*GIB,8*GIB,16*GIB,32*GIB]
        self.memory_per_worker = max(value for value in choices if value <= max(256*MIB,
            min(int(self.saved.get('memory_per_worker', 2*GIB)), self.max_memory // self.workers)))
        if self.automatic:
            self.workers = min(self.max_workers, max(1, resources.cpu_count() - 1))
            self.memory_per_worker = self.max_memory
        self.enabled = bool(self.saved.get('enabled', False))
        self.cache = Cache(Store(self.root / 'work/moons-local'), budget_bytes=GIB, free_bytes=GIB, ttl_seconds=3600)
        self.scratch = self.root / 'work/moons-tasks'
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.tasks = {}
        self.lock, self.stop_event, self.wake = RLock(), Event(), Event()
        self.thread, self.file = None, None
        self.registered, self.last_success = False, 0.
        self.error, self.message, self.submitted = '', 'Ready', 0
        self.recent = []

    def configure(self, *, enabled, workers=None, memory_mib=None, automatic=None):
        if enabled and sys.platform not in ('darwin','linux'):
            raise ValueError('Native Moons supports macOS and Linux. Use the website’s browser contributor on this computer.')
        if enabled and self.file is None and self.error.startswith('Another helper'):
            raise ValueError(self.error)
        automatic = (self.automatic if workers is None and memory_mib is None else False) if automatic is None else automatic
        if type(automatic) is not bool:
            raise ValueError('Choose automatic or manual resources.')
        workers = min(self.max_workers, max(1, resources.cpu_count() - 1)) if automatic else self.workers if workers is None else workers
        choices = (256*MIB, 512*MIB, GIB, 2*GIB, 4*GIB, 8*GIB, 16*GIB, 32*GIB)
        memory = self.max_memory if automatic else self.memory_per_worker if memory_mib is None else memory_mib * MIB
        if not automatic and self.automatic and memory_mib is None:
            memory = max(value for value in choices if value <= max(256*MIB, min(2*GIB, self.max_memory // max(1, workers))))
        if type(enabled) is not bool or type(workers) is not int or not 1 <= workers <= self.max_workers:
            raise ValueError('Choose a supported number of Moons workers.')
        if type(memory) is not int or (not automatic and (memory not in choices or memory*workers > self.max_memory)):
            raise ValueError('The selected workers exceed this computer’s RAM allowance.')
        with self.lock:
            if self.enabled and enabled and (automatic != self.automatic or workers != self.workers or memory != self.memory_per_worker):
                raise ValueError('Pause Moons before changing resource settings.')
            self.enabled, self.workers, self.memory_per_worker, self.automatic = enabled, workers, memory, automatic
            write_json(self.path, {'enabled': enabled, 'workers': workers, 'memory_per_worker': memory, 'automatic': automatic})
            self.error = ''
        self.wake.set()

    def public_state(self):
        with self.lock:
            tasks = list(self.tasks.values())
        return {'enabled': self.enabled, 'automatic': self.automatic, 'running_count': sum(not task.done.is_set() for task in tasks),
            'workers': self.workers, 'max_workers': self.max_workers, 'memory_mib': self.memory_per_worker // MIB,
            'max_memory_mib': self.max_memory // MIB, 'message': self.message, 'error': self.error,
            'submitted': self.submitted, 'recent': self.recent, 'cache': self.cache.summary(), 'tasks': [
                {'id': task.assignment['id'], 'target': task.assignment['specification']['target'],
                 'name': task.assignment['specification']['configuration']['target']['name'],
                 'progress': task.progress, 'count': task.count, 'message': task.message,
                 'evaluations': task.evaluations, 'startedAt': task.started_at, 'updatedAt': task.updated_at} for task in tasks if not task.done.is_set()]}

    def start(self):
        if sys.platform not in ('darwin', 'linux'):
            self.error = 'Exomoons supports macOS and Linux.'
            return False
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = (self.path.parent / 'moons.lock').open('a+b')
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close(); self.file = None
            self.error = 'Another helper is already running Moons for this data folder.'
            return False
        self.thread = Thread(target=self.run, name='local-moons', daemon=True)
        self.thread.start()
        return True

    def task_memory_budget(self, available):
        """Admission uses free RAM and pending allocations, not equal slices per CPU."""
        if not self.automatic:
            return self.memory_per_worker if available is None or available >= self.memory_per_worker + 512*MIB else 0
        reserved = pending = 0
        for task in list(self.tasks.values()):
            if task.done.is_set():
                continue
            rss = resources.process_rss_bytes(task.process.pid) if task.process and task.process.poll() is None else 0
            estimate = task.assignment['memory_bytes']
            reserved += max(estimate, rss or 0)
            pending += max(0, estimate - (rss or 0))
        free = GIB if available is None else available - self.headroom - pending
        return max(0, min(self.max_memory - reserved, free))

    def poll(self, action, *, ready=False, task_memory=None):
        self.sequence += 1
        payload = {'instance': self.instance, 'sequence': self.sequence, 'action': action, 'ready': ready, 'science': self.science,
            'capacity': {'memory_bytes': self.max_memory if self.automatic else self.memory_per_worker * self.workers, 'input_bytes': GIB,
                         'slots': self.workers, 'joint_fits': True,
                         'task_memory_bytes': max(256*MIB, self.memory_per_worker if task_memory is None else task_memory)},
            'work': [{'id': task.assignment['id'], 'attempt': task.assignment['attempt'], 'progress': task.progress or 0}
                     for task in self.tasks.values() if not task.done.is_set()]}
        if action == 'start':
            payload.update(takeover=True)
        result = self.cloud.request('POST', BASE + '/poll', json=payload)
        self.last_success = time.monotonic()
        self.submitted = result['peer']['submitted']
        self.recent = result.get('recent', self.recent)
        return result

    def stop_tasks(self):
        for task in self.tasks.values():
            task.stop.set()
            task.terminate()

    def trim(self):
        self.cache.trim()
        # Only known scratch filenames in private hash directories. Crash
        # leftovers never accumulate as another unbounded light-curve archive.
        pending = []
        for path in self.scratch.iterdir():
            if path.name in self.tasks or path.is_symlink() or not re.fullmatch(r'[a-f0-9]{64}', path.name):
                continue
            if not path.is_dir():
                continue
            for item in path.iterdir():
                if item.is_symlink() or not item.is_file():
                    continue
                if item.name == 'result.json':
                    pending.append(item)
                elif item.name in ('job.json', 'worker.log', 'failure.json', 'progress.json', 'checkpoint.json') or item.name.startswith('.write-'):
                    item.unlink()
            if not any(path.iterdir()):
                path.rmdir()
        size = sum(path.stat().st_size for path in pending)
        for path in sorted(pending, key=lambda value: value.stat().st_mtime):
            stat = path.stat()
            if size > 32*MIB or time.time()-stat.st_mtime > 86400:
                size -= stat.st_size; path.unlink()
                if not any(path.parent.iterdir()):
                    path.parent.rmdir()

    def run(self):
        next_poll = next_trim = 0.
        try:
            while not self.stop_event.is_set():
                with self.lock:
                    self.tasks = {key: task for key, task in self.tasks.items() if not task.done.is_set()}
                now = time.monotonic()
                if now >= next_trim:
                    try:
                        self.trim()
                    except (OSError, ValueError) as error:
                        self.error = str(error)[:500]
                    next_trim = now + 30
                available = bool(self.cloud.user and not self.cloud.connection.get('revoked'))
                interrupted = not self.enabled or not available or self.busy()
                if interrupted:
                    self.stop_tasks()
                    self.message = ('Paused' if not self.enabled else
                                    'Connect this computer to contribute.' if not available else 'Waiting for the observation reduction.')
                    if self.registered and not self.tasks:
                        try:
                            self.poll('pause')
                        except CloudError:
                            pass
                        self.registered = False
                    if not self.tasks:
                        self.reserve(0)
                    self.wake.wait(.5); self.wake.clear()
                    continue
                self.reserve(self.workers)
                now = time.monotonic()
                if now >= next_poll:
                    try:
                        memory = resources.available_memory_bytes()
                        if self.automatic and memory is not None and memory < 512*MIB:
                            # Release one task at a time; its existing checkpoint
                            # path preserves work if another app needs the RAM.
                            for task in reversed(list(self.tasks.values())):
                                if not task.stop.is_set() and not task.done.is_set():
                                    task.error = 'Waiting for available RAM.'
                                    task.stop.set()
                                    break
                        task_memory = self.task_memory_budget(memory)
                        admission = len(self.tasks) < self.workers and task_memory >= 256*MIB
                        response = self.poll('heartbeat' if self.registered else 'start', ready=admission, task_memory=task_memory)
                        self.registered = True
                        assignment = response.get('assignment')
                        if assignment and assignment['id'] not in self.tasks:
                            if assignment['memory_bytes'] > self.memory_per_worker:
                                self.cloud.request('POST', BASE+'/tasks/'+assignment['id']+'/release', json={
                                    'instance': self.instance, 'attempt': assignment['attempt'],
                                    'error': 'Task needs more RAM per worker.', 'retry_after': 30})
                            else:
                                task = Task(self, assignment)
                                with self.lock:
                                    self.tasks[assignment['id']] = task
                                task.thread.start()
                        self.message = (f'{len(self.tasks)} of {self.workers} workers active.' if self.tasks else
                            'Waiting for available RAM.' if not admission else 'Waiting for available work.')
                        next_poll = now + (1 if assignment else 5)
                    except CloudError as error:
                        self.error = str(error)
                        if error.status in (401, 403, 409, 422) or now - self.last_success > 30:
                            self.stop_tasks()
                        if error.status == 409:
                            self.registered = False
                            if 'version' in str(error).lower() or 'runner' in str(error).lower():
                                self.configure(enabled=False)
                                self.error = 'Download the updated helper to continue.'
                        self.message = 'Reconnecting…'
                        next_poll = now + 5
                self.wake.wait(.25); self.wake.clear()
        except Exception:
            logging.exception('Moons coordinator stopped')
            self.error = 'Exomoons stopped. Restart the helper.'
        finally:
            self.stop_tasks()
            for task in list(self.tasks.values()):
                task.thread.join()
            if self.registered:
                try:
                    self.poll('pause')
                except CloudError:
                    pass
            self.reserve(0)
            if self.file:
                self.file.close(); self.file = None

    def stop(self):
        self.stop_event.set(); self.wake.set()
        self.stop_tasks()
        if self.thread:
            self.thread.join(timeout=25)
