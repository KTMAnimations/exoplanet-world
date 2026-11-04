"""Automatic asteroid field searches on this computer.

Each worker slot claims a public DECam field from the website's shared plan,
downloads checksum-verified source images and quality masks, runs the shared
pixel pipeline in an isolated child (`local_runner.asteroids_worker`), fetches
known-object checks only when moving tracklets were found, and uploads the
result. The website repeats the catalog comparison and validates sources,
timestamps and images before tracks enter independent human review. Fields
advance continuously while enabled. Observation reductions take priority:
running children are suspended, their reservations renewed, and resumed after.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from threading import Event, RLock, Thread
import time
from uuid import uuid4

import httpx

from .cloud import CloudError, read_json, write_json
from . import discovery_resources as resources

BASE = '/api/local/asteroids'
GIB = 1024 ** 3
WORKER_MEMORY = int(1.5 * GIB)  # Measured peak child RSS is below 1 GiB; leave headroom.
MAX_WORKERS = 8
HEARTBEAT_SECONDS = 60
SUSPEND_LIMIT_SECONDS = 15 * 60
FIELD_SECONDS = 20 * 60
INPUT_BYTES = 160 * 1024 ** 2


class Stopped(Exception):
    pass


class Slot:
    def __init__(self, pool, index):
        self.pool, self.index = pool, index
        self.stop = Event()
        self.thread = Thread(target=self.run, name=f'asteroids-{index}', daemon=True)
        self.process = None
        self.state, self.message, self.field, self.started_at = 'idle', 'Waiting', None, None
        self.last_heartbeat = 0.
        self.scratch = pool.root / 'work' / 'asteroids-auto' / f'slot-{index}'

    def endpoint(self, suffix):
        return f'{BASE}/slots/{self.index}/{suffix}'

    def alive(self):
        if self.stop.is_set() or self.pool.stop_event.is_set() or not self.pool.enabled:
            raise Stopped()

    def say(self, state, message):
        self.state, self.message = state, str(message)[:200]

    def heartbeat(self, force=False):
        if force or time.monotonic() - self.last_heartbeat >= HEARTBEAT_SECONDS:
            self.pool.cloud.request('POST', self.endpoint('heartbeat'), json={})
            self.last_heartbeat = time.monotonic()

    def run(self):
        backoff = 2
        while not self.stop.is_set() and not self.pool.stop_event.is_set():
            try:
                if not self.pool.enabled or not self.pool.connected():
                    self.say('idle', 'Paused' if not self.pool.enabled else 'Connect this computer to contribute.')
                    self.stop.wait(1); continue
                if self.pool.busy():
                    self.say('waiting', 'Waiting for the observation reduction')
                    self.stop.wait(2); continue
                claim = self.pool.cloud.request('POST', self.endpoint('claim'),
                                                json={'runtime': 'native', 'implementation_sha256': self.pool.science})
                if claim['state'] == 'ready':
                    self.field_run(claim['packet'])
                    backoff = 2
                elif claim['state'] == 'preparing':
                    self.say('preparing', claim.get('message') or 'Choosing a public field')
                    self.stop.wait(2)
                else:
                    self.say('waiting', claim.get('message') or 'Waiting for available fields')
                    self.stop.wait(min(60, max(2, int(claim.get('retry_after', 30)))))
            except Stopped:
                self.say('idle', 'Paused' if not self.pool.enabled else 'Stopped')
            except CloudError as error:
                self.say('error', str(error))
                self.pool.error = str(error)[:500]
                if error.status == 409:
                    self.pool.disable(str(error))
                elif error.status in (401, 403, 428):
                    self.pool.disable(str(error))
                self.stop.wait(backoff); backoff = min(60, backoff * 2)
            except Exception as error:  # Keep the slot alive; field_run released the field.
                logging.exception('Asteroid slot %s failed', self.index)
                self.say('error', str(error))
                self.stop.wait(backoff); backoff = min(60, backoff * 2)
        self.say('idle', 'Stopped')

    def terminate(self):
        process = self.process
        if process and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGCONT)
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=5)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try: os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError: pass
        self.process = None

    def download(self, work, inputs):
        """Every image and mask, verified against the website's receipt."""
        total = 0
        prefix = f'fields/{work["id"]}'
        for slot in range(len(work['files'])):
            self.alive(); self.heartbeat()
            self.say('downloading', f'Downloading images {slot + 1} / {len(work["files"])}')
            receipt = self.pool.cloud.request('GET', self.endpoint(f'{prefix}/sources/{slot}'), timeout=httpx.Timeout(180, connect=10))
            # Lazy packets carry receipts only after the website fetched the source.
            work['files'][slot] = receipt
            expected, size = receipt['stored_sha256'], int(receipt['bytes'])
            total += size
            if total > INPUT_BYTES: raise ValueError('This field exceeds the input transfer limit')
            target = inputs / f'input-{slot}.fits.gz'
            digest = hashlib.sha256()
            with self.pool.transfers, self.pool.cloud.stream(self.endpoint(f'{prefix}/files/{slot}')) as response, target.open('wb') as output:
                for chunk in response.iter_bytes(256 * 1024):
                    self.alive()
                    digest.update(chunk); output.write(chunk)
            if target.stat().st_size != size or digest.hexdigest() != expected:
                raise ValueError('Source image checksum mismatch')

    def checks(self, work):
        """Known-object checks run on the website, one per exposure."""
        results = [None] * len(work['rows'])

        def one(row):
            try:
                results[row] = self.pool.cloud.request('GET', self.endpoint(f'fields/{work["id"]}/known/{row}'), timeout=httpx.Timeout(120, connect=10))
            except CloudError as error:
                results[row] = {'exposure': work['rows'][row]['obs_id'], 'reason': str(error)[:300]}
        with ThreadPoolExecutor(2) as pool: list(pool.map(one, range(len(work['rows']))))
        return results

    def field_run(self, work):
        self.field, self.started_at = work, time.time()
        timing = {}
        started = time.monotonic()
        shutil.rmtree(self.scratch, ignore_errors=True)
        inputs = self.scratch / 'inputs'; inputs.mkdir(parents=True)
        try:
            self.heartbeat(force=True)
            began = time.monotonic()
            try:
                self.download(work, inputs)
            except (ValueError, CloudError, OSError) as error:
                if isinstance(error, CloudError) and error.status in (401, 403, 409, 428): raise
                return self.fail(work, 'transient', f'Download failed: {error}', None, timing, started)
            timing['download_seconds'] = time.monotonic() - began
            write_json(self.scratch / 'job.json', {'packet': work})
            env = {**os.environ, 'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1',
                   'NUMBA_NUM_THREADS': '1', 'PYTHONPATH': os.pathsep.join(sys.path)}
            with (self.scratch / 'worker.log').open('w') as log:
                self.process = subprocess.Popen([sys.executable, '-m', 'local_runner.asteroids_worker', str(self.scratch)],
                                                env=env, stdout=log, stderr=log, start_new_session=True)
            began, checked, suspended = time.monotonic(), False, None
            while True:
                self.alive()
                if self.pool.busy():
                    # Observation work has priority: pause the child, keep the lease.
                    if suspended is None:
                        os.killpg(self.process.pid, signal.SIGSTOP); suspended = time.monotonic()
                    self.say('waiting', 'Paused for the observation reduction')
                    if time.monotonic() - suspended > SUSPEND_LIMIT_SECONDS: raise Stopped()
                    self.heartbeat(); self.stop.wait(1); continue
                if suspended is not None:
                    os.killpg(self.process.pid, signal.SIGCONT); began += time.monotonic() - suspended; suspended = None
                self.heartbeat()
                analyzed = read_json(self.scratch / 'analyzed.json')
                if analyzed and not checked:
                    checked = True
                    timing['analysis_seconds'] = analyzed.get('analysis_seconds', time.monotonic() - began)
                    if analyzed['tracks']:
                        self.say('checking', f'Checking known objects for {analyzed["tracks"]} moving tracklet{"s" if analyzed["tracks"] != 1 else ""}')
                        catalog = time.monotonic()
                        write_json(self.scratch / 'checks.json', self.checks(work))
                        timing['catalog_seconds'] = time.monotonic() - catalog
                elif not analyzed:
                    self.say('analyzing', (read_json(self.scratch / 'progress.json', {}) or {}).get('message') or 'Measuring exposures')
                if self.process.poll() is not None: break
                if time.monotonic() - began > FIELD_SECONDS:
                    self.terminate()
                    return self.fail(work, 'transient', 'The field analysis exceeded its time limit', None, timing, started)
                self.stop.wait(.25)
            self.process = None
            submission = read_json(self.scratch / 'submission.json')
            if not submission:
                failure = read_json(self.scratch / 'failure.json') or {'kind': 'transient', 'message': 'The analysis process stopped unexpectedly'}
                if failure['kind'] == 'version':
                    self.pool.disable('Download the updated helper to continue automatic asteroid search.')
                    raise Stopped()
                if failure['kind'] == 'runtime':
                    # A broken local installation must not consume shared fields.
                    self.pool.disable(f'Asteroid analysis could not start on this computer: {failure["message"]}')
                    raise Stopped()
                return self.fail(work, failure['kind'], failure['message'], failure.get('manifest'), timing, started)
            self.say('uploading', 'Uploading measured tracklets')
            began = time.monotonic()
            timing['seconds'] = time.monotonic() - started
            outcome = self.pool.cloud.request('POST', self.endpoint(f'fields/{work["id"]}/result'),
                                              json={**submission, 'timing': {k: round(v, 3) for k, v in timing.items()}},
                                              timeout=httpx.Timeout(180, connect=10))
            timing['upload_seconds'] = time.monotonic() - began
            self.pool.record(work, outcome, timing)
            self.field = None
        except BaseException:
            # Stopping, pausing too long or an unexpected error returns the
            # field to the shared plan immediately instead of waiting for expiry.
            if self.field:
                self.terminate()
                try: self.pool.cloud.request('POST', self.endpoint('release'), json={})
                except (CloudError, OSError): pass
            raise
        finally:
            self.terminate()
            self.field = None
            shutil.rmtree(self.scratch, ignore_errors=True)

    def fail(self, work, kind, message, manifest, timing, started):
        timing['seconds'] = time.monotonic() - started
        try:
            self.pool.cloud.request('POST', self.endpoint(f'fields/{work["id"]}/failure'),
                                    json={'packet_sha256': work['sha256'], 'message': str(message)[:500], 'kind': kind,
                                          'field_manifest': manifest, 'timing': {k: round(v, 3) for k, v in timing.items()}})
        except CloudError as error:
            if error.status in (401, 403, 409, 428): raise
        self.pool.record(work, {'state': 'failed', 'reason': message}, timing)
        self.field = None


class AsteroidPool:
    def __init__(self, cloud, root, busy=lambda: False, reserve=lambda count: None):
        from app.asteroids.device import source_hashes
        self.cloud, self.root, self.busy, self.reserve = cloud, Path(root), busy, reserve
        self.path = self.root / 'private' / 'asteroids.json'
        saved = read_json(self.path, {}) or {}
        total = resources.memory()[0] or 8 * GIB
        self.max_workers = max(1, min(MAX_WORKERS, resources.cpu_count() - 1, int(total * .6) // WORKER_MEMORY))
        self.workers = max(1, min(self.max_workers, int(saved.get('workers') or min(4, self.max_workers))))
        self.enabled = bool(saved.get('enabled', False))
        self.science = source_hashes()
        self.instance = str(uuid4())
        self.slots = []
        self.stop_event = Event()
        self.lock = RLock()
        from threading import BoundedSemaphore
        self.transfers = BoundedSemaphore(4)
        self.error, self.recent = '', []
        self.totals = {'fields': 0, 'failed': 0, 'unmatched': 0, 'catalog_match': 0, 'seconds': 0.}
        self.thread = None

    def connected(self):
        return bool(self.cloud.user and not self.cloud.connection.get('revoked'))

    def configure(self, *, enabled, workers=None):
        if type(enabled) is not bool or (workers is not None and (type(workers) is not int or not 1 <= workers <= self.max_workers)):
            raise ValueError('Choose a supported number of asteroid workers.')
        if enabled and sys.platform not in ('darwin', 'linux'):
            raise ValueError('Automatic asteroid search runs on macOS and Linux. Use the website on this computer.')
        with self.lock:
            if workers is not None and workers != self.workers and self.enabled and enabled:
                raise ValueError('Pause asteroid search before changing the number of workers.')
            self.enabled, self.workers = enabled, workers or self.workers
            self.error = ''
            write_json(self.path, {'enabled': self.enabled, 'workers': self.workers})
            self._resize()

    def disable(self, message):
        with self.lock:
            self.enabled = False
            write_json(self.path, {'enabled': False, 'workers': self.workers})
            self.error = str(message)[:500]
            self.reserve(0)

    def _resize(self):
        wanted = self.workers if self.enabled else 0
        self.reserve(wanted)
        while len(self.slots) < wanted:
            slot = Slot(self, len(self.slots)); self.slots.append(slot); slot.thread.start()
        while len(self.slots) > wanted:
            slot = self.slots.pop(); slot.stop.set()

    def start(self):
        if sys.platform not in ('darwin', 'linux'):
            return False
        with self.lock: self._resize()
        return True

    def stop(self):
        self.stop_event.set()
        for slot in self.slots: slot.stop.set()
        for slot in self.slots: slot.thread.join(timeout=10)
        self.reserve(0)

    def record(self, work, outcome, timing):
        with self.lock:
            tracks = outcome.get('tracks') or {}
            if outcome.get('state') == 'failed': self.totals['failed'] += 1
            else:
                self.totals['fields'] += 1
                self.totals['unmatched'] += tracks.get('unmatched', 0)
                self.totals['catalog_match'] += tracks.get('catalog_match', 0)
                self.totals['seconds'] += timing.get('seconds', 0)
            self.recent = ([{'search': {k: work['search'][k] for k in ('date', 'ra', 'dec')}, 'state': outcome.get('state', 'searched'),
                             'tracks': tracks, 'reason': outcome.get('reason'), 'seconds': round(timing.get('seconds', 0), 1)}] + self.recent)[:12]

    def public_state(self):
        with self.lock:
            slots = [{'index': s.index, 'state': s.state, 'message': s.message,
                      'field': {k: s.field['search'][k] for k in ('date', 'ra', 'dec')} if s.field else None,
                      'started_at': s.started_at if s.field else None} for s in self.slots]
            searched = self.totals['fields']
            return {'enabled': self.enabled, 'workers': self.workers, 'max_workers': self.max_workers,
                    'running_count': sum(1 for s in slots if s['field']), 'slots': slots, 'error': self.error,
                    'totals': {k: v for k, v in self.totals.items() if k != 'seconds'},
                    'mean_seconds': round(self.totals['seconds'] / searched, 1) if searched else None, 'recent': self.recent}
