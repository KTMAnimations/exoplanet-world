"""One low-priority native discovery search, coordinated by the shared website."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event, Thread
import time

from .cloud import CloudError, read_json, write_json


class DiscoveryClient:
    def __init__(self, cloud, root, busy=lambda: False):
        self.cloud, self.root, self.busy = cloud, Path(root), busy
        self.path = self.root / 'private/discovery.json'
        self.saved = read_json(self.path, {})
        self.process = None
        self.log = None
        self.paused = False
        self.elapsed = 0.
        self.last = time.monotonic()
        self.stop_event = Event()
        self.thread = None
        self.message = 'Enable this computer on the website’s Discover page.'
        self.error = ''
        self.enabled = False

    def start(self):
        self.thread = Thread(target=self.run, name='local-discovery', daemon=True)
        self.thread.start()

    def directory(self):
        assignment = self.saved['assignment']
        return self.root / 'work/discovery/local' / assignment['job']['id'] / assignment['attempt']

    def public_state(self):
        return {'enabled': self.enabled, 'message': self.message, 'error': self.error,
                'running': bool(self.process and self.process.poll() is None and not self.paused)}

    def suspend(self, paused):
        if self.process and self.process.poll() is None and paused != self.paused:
            os.killpg(self.process.pid, signal.SIGSTOP if paused else signal.SIGCONT)
            self.paused = paused

    def terminate(self):
        if self.process and self.process.poll() is None:
            try:
                self.suspend(False)
                os.killpg(self.process.pid, signal.SIGTERM)
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=3)
            except ProcessLookupError:
                pass
        self.process = None
        if self.log: self.log.close(); self.log = None
        self.paused = False

    def clear(self):
        self.terminate()
        self.saved = {}
        write_json(self.path, self.saved)

    def launch(self, assignment):
        from app.discovery.limits import check_capacity
        from app.discovery.archive import atomic_json
        check_capacity()
        self.saved = {'assignment': assignment, 'device': self.cloud.connection.get('id'),
                      'owner': self.cloud.user['id'], 'server': self.cloud.server}
        write_json(self.path, self.saved)
        directory = self.directory()
        directory.mkdir(parents=True, exist_ok=True)
        atomic_json(directory / 'job.json', assignment['job'])
        self.log = (directory / 'process.log').open('ab')
        env = {**os.environ, 'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1',
               'NUMEXPR_NUM_THREADS': '1', 'MPLBACKEND': 'Agg',
               'EXOPLANET_WORLD_DISCOVERY_CURRENT_JOB': assignment['job']['id']}
        self.process = subprocess.Popen([sys.executable, '-m', 'app.discovery.process', str(directory)],
            cwd=Path(__file__).resolve().parent.parent / 'worker', env=env,
            stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log, start_new_session=True)
        self.elapsed, self.last, self.paused = 0., time.monotonic(), False

    def tick(self):
        from app.discovery.remote_bundle import protocol, export_bundle, digest
        from app.discovery.limits import JOB_BYTES, FREE_BYTES, disk_bytes
        import shutil
        if not self.cloud.user or self.cloud.connection.get('revoked'):
            self.terminate()
            self.message = 'Connect this computer to run discovery.'
            return
        if self.saved and (self.saved.get('device') != self.cloud.connection.get('id')
                           or self.saved.get('owner') != self.cloud.user['id'] or self.saved.get('server') != self.cloud.server):
            self.clear()
        now = time.monotonic()
        self.elapsed += now - self.last if self.process and not self.paused else 0
        self.last = now
        active = self.saved.get('assignment')
        busy = bool(self.busy())
        abandon = False
        progress = {}
        if active:
            directory = self.directory()
            progress = read_json(directory / 'progress.json', {})
            if self.process and self.process.poll() is None:
                if busy: self.suspend(True)
                if self.elapsed > 1200 or disk_bytes([directory]) > JOB_BYTES or shutil.disk_usage(directory).free < FREE_BYTES:
                    self.terminate()
                    self.error = 'The local search reached its time or storage budget; retained evidence is safe.'
            if not self.process or self.process.poll() is not None:
                self.terminate()
                abandon = not (directory / 'outcome.json').exists()
        payload = {'protocol': protocol(), 'platform': sys.platform, 'busy': busy, 'error': self.error[:500],
                   'job': active['job']['id'] if active else None, 'attempt': active['attempt'] if active else None,
                   'progress': max(0, min(100, int(progress.get('progress', 0)))),
                   'message': str(progress.get('message', 'Searching on this computer'))[:500], 'abandon': abandon}
        response = self.cloud.request('POST', '/api/local/discovery/poll', json=payload, timeout=20)
        if self.stop_event.is_set():
            self.terminate()
            return
        self.enabled = response['enabled']
        self.error = response.get('error', '')
        incoming = response.get('assignment')
        if not incoming:
            self.clear()
            self.message = response.get('message', 'Waiting for a search')
            return
        if active and (incoming['attempt'] != active['attempt'] or incoming['job']['id'] != active['job']['id']):
            self.clear()
            active = None
        if active:
            self.saved['assignment'] = incoming
            write_json(self.path, self.saved)
        elif response.get('run') and not busy and sys.platform in {'darwin', 'linux'}:
            self.launch(incoming)
        else:
            return
        self.suspend(not response.get('run') or busy)
        self.message = ('Paused with the shared survey' if not response.get('run') and not busy else
                        'Waiting for local observations' if busy else 'Finishing this search, then pausing' if not self.enabled else
                        str(progress.get('message', 'Searching on this computer')))
        directory = self.directory()
        if (directory / 'outcome.json').exists() and (not self.process or self.process.poll() is not None):
            self.terminate()
            self.message = 'Syncing discovery evidence'
            package = directory / 'results.zip'
            if package.exists():
                checksum = digest(package)
            else:
                temporary = directory / 'results.partial'
                checksum = export_bundle(directory, temporary, incoming)
                temporary.replace(package)
            with package.open('rb') as stream:
                self.cloud.request('POST', f"/api/local/discovery/jobs/{incoming['job']['id']}/results",
                    content=stream, headers={'Content-Type': 'application/zip', 'x-local-attempt': incoming['attempt'],
                                           'x-content-sha256': checksum}, timeout=150)
            from app.discovery.ledger import sync_files
            sync_files(directory)
            self.clear()
            self.error = ''
            self.message = 'Discovery result synced to the shared survey'

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.tick()
            except CloudError as exc:
                self.error = str(exc)
                # Stop computation as soon as server coordination is lost. A
                # retained completed package can retry while its lease is valid.
                self.suspend(True)
                if exc.status in {401, 409, 422, 428}: self.clear()
            except Exception as exc:
                self.suspend(True)
                self.error = str(exc)[:500]
                logging.exception('Local discovery paused')
            self.stop_event.wait(10)
        self.terminate()

    def stop(self):
        self.stop_event.set()
        # Joining is bounded by the current outbound request; terminate compute
        # immediately, even if an evidence transfer is still unwinding.
        self.terminate()
        if self.thread: self.thread.join(timeout=25)
