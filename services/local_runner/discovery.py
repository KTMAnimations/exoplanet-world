"""Independent native discovery workers coordinated by the shared website."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import json
import logging
import os
from pathlib import Path
from queue import Empty
import re
import shutil
import signal
import sys
from threading import BoundedSemaphore, Event, RLock, Thread
import time
import zipfile
from uuid import UUID

from .cloud import CloudError, read_json, write_json
from . import discovery_resources


class CatalogAcknowledgements:
    """Bounded hints learned only after this server accepts complete evidence."""
    def __init__(self, cloud, root):
        self.cloud = cloud
        self.path = Path(root) / 'private/discovery-catalogs.json'
        self.lock = RLock()
        self.identity, self.files = None, {}

    def _refresh(self):
        from app.discovery.remote_bundle import catalog_destination, SHA, JOB_BYTES
        identity = {'server': self.cloud.server, 'device': self.cloud.connection.get('id'),
                    'owner': (self.cloud.user or {}).get('id')}
        if identity == self.identity:
            return
        self.identity, self.files = identity, {}
        saved = read_json(self.path, {})
        if not isinstance(saved, dict) or saved.get('identity') != identity or saved.get('schema') != 1:
            return
        files = saved.get('files', {})
        if not isinstance(files, dict):
            return
        for name, description in list(files.items())[-1024:]:
            if (isinstance(name, str) and catalog_destination(name) is not None and isinstance(description, dict)
                    and type(description.get('size')) is int and 0 <= description['size'] <= JOB_BYTES
                    and isinstance(description.get('sha256'), str) and re.fullmatch(SHA, description['sha256'])):
                self.files[name] = {'size': description['size'], 'sha256': description['sha256']}

    def _save(self):
        try:
            write_json(self.path, {'schema': 1, 'identity': self.identity, 'files': self.files})
        except OSError:
            logging.warning('Could not persist discovery catalog acknowledgements', exc_info=True)

    def known(self):
        with self.lock:
            self._refresh()
            return dict(self.files)

    def remember(self, package, *, identity=None):
        from app.discovery.remote_bundle import catalog_destination
        try:
            with zipfile.ZipFile(package) as archive:
                files = json.loads(archive.read('manifest.json'))['files']
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            return  # Optional transfer hints cannot undo a successful receipt.
        if not isinstance(files, dict):
            return
        with self.lock:
            self._refresh()
            if identity is not None and identity != self.identity:
                return
            for name, description in files.items():
                if catalog_destination(name) is not None:
                    self.files.pop(name, None)
                    self.files[name] = description
            self.files = dict(list(self.files.items())[-1024:])
            self._save()

    def forget(self):
        with self.lock:
            self._refresh()
            self.files.clear()
            self._save()


class DiscoveryClient:
    def __init__(self, cloud, root, busy=lambda: False, *, slot=0, slots=1, catalogs=None, upload_slots=None):
        self.cloud, self.root, self.busy = cloud, Path(root), busy
        self.slot, self.slots = slot, slots
        self.path = self.root / 'private' / ('discovery.json' if not slot else f'discovery-{slot}.json')
        self.saved = read_json(self.path, {})
        self._worker = None
        self._process = None
        self._lock = RLock()
        self.paused = False
        self.completed = False
        self.completion = {}
        self.elapsed = 0.
        self.last = time.monotonic()
        self.stop_event = Event()
        self.thread = None
        self.message = 'Enable this computer on the website’s Discover page.'
        self.error = ''
        self.enabled = False
        self.synced_count = 0
        self.poll_seconds = 10
        self.retiring = False
        self.catalogs = catalogs or CatalogAcknowledgements(cloud, root)
        self.upload_slots = upload_slots or BoundedSemaphore(4)

    @property
    def process(self):
        return self._worker.process if self._worker else self._process

    @process.setter
    def process(self, process):
        if self._worker:
            self._worker.process = process
        else:
            self._process = process

    def start(self):
        self.thread = Thread(target=self.run, name=f'local-discovery-{self.slot}', daemon=True)
        self.thread.start()

    def directory(self):
        assignment = self.saved['assignment']
        return self.root / 'work/discovery/local' / assignment['job']['id'] / assignment['attempt']

    def public_state(self):
        process = self.process
        return {'enabled': self.enabled, 'message': self.message, 'error': self.error, 'slot': self.slot,
                'running': bool(self.saved and process and process.poll() is None and not self.paused and not self.completed),
                'synced_count': self.synced_count}

    def suspend(self, paused):
        with self._lock:
            process = self.process
            if process and process.poll() is None and paused != self.paused:
                from app.discovery import ledger
                try:
                    if paused:
                        with ledger.writer_barrier(): os.killpg(process.pid, signal.SIGSTOP)
                    else:
                        os.killpg(process.pid, signal.SIGCONT)
                except ProcessLookupError:
                    return
                self.paused = paused

    def terminate(self):
        with self._lock:
            if self._worker:
                self._worker.close()
            elif self._process:
                from app.discovery.execution import terminate
                terminate(self._process)
                self._process = None
            self.paused = False

    def clear(self, *, keep_worker=False):
        if not keep_worker:
            self.terminate()
        else:
            # An idle warm process must be able to read the next command even
            # when its previous job finished at the same time as a global pause.
            self.suspend(False)
        if self.saved:
            from app.discovery import ledger
            ledger.sync_files(self.directory())
            ledger.release(self.saved['assignment']['job']['id'])
        if self._worker:
            self._worker.job = self._worker.path = None
        self.saved = {}
        self.completed, self.completion = False, {}
        write_json(self.path, self.saved)

    def launch(self, assignment):
        from app.discovery.execution import Worker
        from app.discovery.archive import atomic_json
        with self._lock:
            if self.stop_event.is_set():
                return
            self.saved = {'assignment': assignment, 'device': self.cloud.connection.get('id'),
                          'owner': self.cloud.user['id'], 'server': self.cloud.server}
            write_json(self.path, self.saved)
            directory = self.directory()
            directory.mkdir(parents=True, exist_ok=True)
            job = copy.deepcopy(assignment['job'])
            atomic_json(directory / 'job.json', job)
            self._worker = self._worker or Worker()
            # A failed idle poll may have stopped the warm child. Resume it
            # before dispatch, while the same lock excludes shutdown/pause.
            self.suspend(False)
            self._worker.assign({'path': str(directory / 'job.json'), 'data': job})
            self.elapsed, self.last, self.paused = 0., time.monotonic(), False
            self.completed, self.completion = False, {}

    def collect_completion(self):
        """Notice child completion promptly without another server poll timer."""
        if not self._worker or not self.saved or self.completed:
            return False
        while True:
            try:
                response = self._worker.responses.get_nowait()
            except Empty:
                return False
            if response.get('job') == self.saved['assignment']['job']['id']:
                self.completed, self.completion = True, response
                return True
            if response.get('worker_exited'):
                return True

    def tick(self):
        # A durable acceptance record survives a crash during local cleanup.
        # Finish it before reconnecting or taking another assignment.
        if self.saved.get('receipt'):
            return self.finish_synced()
        from app.discovery.remote_bundle import protocol
        from app.discovery.limits import JOB_BYTES, FREE_BYTES, CapacityError, check_capacity
        from app.discovery import ledger
        import shutil
        self.poll_seconds = 10
        if not self.cloud.user or self.cloud.connection.get('revoked'):
            self.clear()
            self.message = 'Connect this computer to run discovery.'
            return False
        if self.saved and (self.saved.get('device') != self.cloud.connection.get('id')
                           or self.saved.get('owner') != self.cloud.user['id'] or self.saved.get('server') != self.cloud.server):
            self.clear()
        self.collect_completion()
        now = time.monotonic()
        self.elapsed += now - self.last if self.process and not self.paused and not self.completed else 0
        self.last = now
        active = self.saved.get('assignment')
        observations_busy = bool(self.busy())
        available = discovery_resources.available_memory_bytes() if not active else None
        memory_busy = available is not None and available < 3 * discovery_resources.GIB
        storage_busy = False
        budget_error = ''
        if not active:
            try:
                check_capacity()
            except CapacityError as exc:
                storage_busy, budget_error = True, str(exc)
        busy = observations_busy or memory_busy or storage_busy or self.retiring
        if not active and (memory_busy or storage_busy):
            # Reclaim idle numerical caches instead of letting warm processes
            # permanently prevent admission when the computer is low on RAM.
            self.terminate()
        abandon = False
        progress = {}
        if active:
            directory = self.directory()
            progress = read_json(directory / 'progress.json', {})
            used = ledger.sync_files(directory)
            # Transfer copies count toward total retained storage, but must not
            # invalidate completed scientific evidence after a failed upload.
            transfer_bytes = sum(path.stat().st_size for name in ('results.zip', 'results.partial')
                                 if (path := directory / name).is_file())
            science_used = max(0, used - transfer_bytes)
            try:
                check_capacity(max(0, JOB_BYTES-used), job_id=active['job']['id'])
            except CapacityError as exc:
                # A full local quota must not prevent an abandon heartbeat or
                # upload of a finished result that is already on disk.
                self.terminate()
                budget_error = str(exc)
            if self.completed and not (directory / 'outcome.json').exists():
                self.terminate()
                budget_error = 'The numerical worker stopped before completing this search; retained evidence is safe.'
            if self.process and self.process.poll() is None and not self.completed:
                if observations_busy: self.suspend(True)
                rss = discovery_resources.process_rss_bytes(self.process.pid)
                if (self.elapsed > 1200 or science_used > JOB_BYTES or shutil.disk_usage(directory).free < FREE_BYTES
                        or (rss is not None and rss > discovery_resources.PROCESS_MEMORY_BYTES)):
                    self.terminate()
                    budget_error = 'The local search reached its time, memory or storage budget; retained evidence is safe.'
            if not self.process or self.process.poll() is not None:
                self.terminate()
                abandon = not (directory / 'outcome.json').exists()
            if science_used > JOB_BYTES:
                self.terminate()
                abandon = True
                budget_error = 'The local search exceeded its evidence budget; retained evidence is safe.'
        if budget_error: self.error = budget_error
        payload = {'protocol': protocol(), 'platform': sys.platform, 'busy': busy, 'error': self.error[:500],
                   'slot': self.slot, 'slots': self.slots,
                   'job': active['job']['id'] if active else None, 'attempt': active['attempt'] if active else None,
                   'progress': max(0, min(100, int(progress.get('progress', 0)))),
                   'message': str(progress.get('message', 'Searching on this computer'))[:500], 'abandon': abandon}
        response = self.cloud.request('POST', '/api/local/discovery/poll', json=payload, timeout=20)
        next_poll = time.monotonic() + 10
        if self.stop_event.is_set():
            self.terminate()
            return False
        self.enabled = response['enabled']
        delay = response.get('poll_seconds', 10)
        if type(delay) is int and 2 <= delay <= 10:
            self.poll_seconds = delay
        self.error = response.get('error') or budget_error
        incoming = response.get('assignment')
        if not incoming:
            self.clear(keep_worker=not active)
            self.message = ('Waiting for available memory' if memory_busy else budget_error if storage_busy else
                            response.get('message', 'Waiting for a search'))
            return False
        if active and (incoming['attempt'] != active['attempt'] or incoming['job']['id'] != active['job']['id']):
            self.clear()
            active = None
        if active:
            self.saved['assignment'] = incoming
            write_json(self.path, self.saved)
        elif response.get('run') and not busy and sys.platform in {'darwin', 'linux'}:
            self.launch(incoming)
        else:
            return False
        if self.stop_event.is_set():
            self.terminate()
            return False
        if not self.completed:
            self.suspend(not response.get('run') or busy)
        self.message = ('Paused with the shared survey' if not response.get('run') and not busy else
                        'Waiting for local observations' if busy else 'Finishing this search, then pausing' if not self.enabled else
                        str(progress.get('message', 'Searching on this computer')))
        directory = self.directory()
        if (directory / 'outcome.json').exists() and (self.completed or not self.process or self.process.poll() is not None):
            return self.sync_completed(incoming, next_poll)
        return False

    def sync_completed(self, incoming, next_poll):
        self.message = 'Waiting to sync discovery evidence'
        while not self.stop_event.is_set():
            remaining = next_poll - time.monotonic()
            if remaining <= 0:
                return True  # Renew the normal heartbeat before waiting again.
            if not self.upload_slots.acquire(timeout=min(.25, remaining)):
                continue
            try:
                if self.stop_event.is_set():
                    return False
                if (not self.cloud.user or self.cloud.connection.get('revoked')
                        or self.saved.get('device') != self.cloud.connection.get('id')
                        or self.saved.get('owner') != self.cloud.user['id']
                        or self.saved.get('server') != self.cloud.server):
                    return True
                return self._sync_evidence(incoming)
            finally:
                self.upload_slots.release()
        return False

    def _sync_evidence(self, incoming):
        from app.discovery.remote_bundle import export_bundle, digest
        self.message = 'Syncing discovery evidence'
        directory = self.directory()
        package = directory / 'results.zip'
        if package.exists():
            checksum = digest(package)
        else:
            # Wait for an upload slot before packaging, so earlier successful
            # uploads can contribute their acknowledged immutable catalog hints.
            temporary = directory / 'results.partial'
            checksum = export_bundle(directory, temporary, incoming,
                known_catalogs={} if self.saved.get('full_catalogs') else self.catalogs.known())
            temporary.replace(package)
        try:
            with package.open('rb') as stream:
                accepted = self.cloud.request('POST', f"/api/local/discovery/jobs/{incoming['job']['id']}/results",
                    content=stream, headers={'Content-Type': 'application/zip', 'x-local-attempt': incoming['attempt'],
                                           'x-content-sha256': checksum}, timeout=150)
        except CloudError as exc:
            if exc.status != 424:
                raise
            # A definitive cache miss happened before publication. Retry the
            # same evidence in full; an uncertain network outcome keeps the
            # original ZIP and checksum for exact receipt replay instead.
            self.saved['full_catalogs'] = True
            write_json(self.path, self.saved)
            self.catalogs.forget()
            package.unlink()
            self.message = 'Sending complete retained catalog evidence'
            return True
        if not isinstance(accepted, dict) or accepted.get('accepted') is not True:
            raise CloudError('The server did not confirm receipt of discovery evidence; local files are retained.')
        self.catalogs.remember(package, identity={key: self.saved[key] for key in ('server', 'device', 'owner')})
        # The authenticated response acknowledges this exact attempt/checksum;
        # the server validates every scientific file before returning acceptance.
        self.saved['receipt'] = {'job': incoming['job']['id'], 'attempt': incoming['attempt'], 'sha256': checksum}
        return self.finish_synced()

    def finish_synced(self):
        """Remove only this server-accepted attempt; retry safely after a crash."""
        from app.discovery.remote_bundle import digest
        assignment, receipt = self.saved['assignment'], self.saved['receipt']
        job, attempt = str(UUID(assignment['job']['id'])), str(UUID(assignment['attempt']))
        if (receipt.get('job') != job or receipt.get('attempt') != attempt
                or not isinstance(receipt.get('sha256'), str) or not re.fullmatch(r'[a-f0-9]{64}', receipt['sha256'])):
            raise ValueError('Invalid discovery acceptance record; local evidence is retained.')
        directory = self.directory()
        expected = self.root.resolve() / 'work/discovery/local' / job / attempt
        if directory.is_symlink() or directory.resolve() != expected:
            raise ValueError('Unsafe discovery cleanup path; local evidence is retained.')
        package = directory / 'results.zip'
        if package.is_symlink() or (package.exists() and digest(package) != receipt['sha256']):
            raise ValueError('Discovery evidence changed after acceptance; local files are retained.')
        write_json(self.path, self.saved)
        receipt_directory = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(receipt_directory)
        finally:
            os.close(receipt_directory)
        # rmtree does not follow links inside the attempt. The persisted receipt
        # stays in the slot state until deletion and ledger reconciliation finish.
        if directory.exists():
            shutil.rmtree(directory)
        # A shutdown or reconnect during upload must never leave an idle child
        # running, but a successful acknowledgement can still clear this slot.
        recycle = self.stop_event.is_set()
        if self._worker:
            self._worker.completed += 1
            recycle |= self._worker.completed >= 16 or self.completion.get('rss_bytes', 0) > 2500 * 1024**2
        if recycle:
            if self._worker: self._worker.completed = 0
        self.clear(keep_worker=not recycle)
        self.synced_count += 1
        self.error = ''
        self.message = 'Discovery result synced to the shared survey'
        return True

    def run(self):
        try:
            while not self.stop_event.is_set():
                if self.retiring and not self.saved:
                    break
                immediate = False
                try:
                    immediate = self.tick()
                except CloudError as exc:
                    self.error = str(exc)
                    if exc.status in {401, 409, 422, 428}:
                        self.clear()
                    else:
                        self.suspend(True)
                except Exception as exc:
                    self.terminate()
                    self.error = str(exc)[:500]
                    logging.exception('Local discovery paused')
                if immediate:
                    continue
                deadline = time.monotonic() + self.poll_seconds
                while not self.stop_event.wait(.25) and time.monotonic() < deadline:
                    if self.collect_completion():
                        break
        finally:
            self.terminate()

    def stop(self):
        self.stop_event.set()
        self.terminate()
        if self.thread: self.thread.join(timeout=25)


class DiscoveryPool:
    """One independently coordinated slot per admitted CPU/memory allowance."""
    def __init__(self, cloud, root, busy=lambda: False, *, workers=None):
        self.root = Path(root)
        self.resources = discovery_resources.resources()
        self.worker_count = max(1, min(32, workers if workers is not None else self.resources['workers']))
        # Set before lazily importing numerical limits. Respect both supported
        # explicit configuration names; launch config also sets this early.
        if not any(name in os.environ for name in ('EXOPLANET_WORLD_DISCOVERY_EVIDENCE_BYTES', 'EXORELAY_DISCOVERY_EVIDENCE_BYTES')):
            os.environ['EXOPLANET_WORLD_DISCOVERY_EVIDENCE_BYTES'] = str(discovery_resources.evidence_budget(self.worker_count))
        catalogs = CatalogAcknowledgements(cloud, self.root)
        upload_slots = BoundedSemaphore(4)
        self.clients = [DiscoveryClient(cloud, self.root, busy, slot=slot, slots=self.worker_count,
                                       catalogs=catalogs, upload_slots=upload_slots)
                        for slot in range(self.worker_count)]
        self.retired = []
        self._file = None
        self._lock = RLock()
        self.error = ''

    def start(self):
        if sys.platform not in {'darwin', 'linux'}:
            self.error = 'Discovery currently supports macOS and Linux.'
            return False
        import fcntl
        with self._lock:
            if self._file is not None:
                return True
            path = self.root / 'private/discovery.lock'
            path.parent.mkdir(parents=True, exist_ok=True)
            stream = path.open('a+b')
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                stream.close()
                self.error = 'Another local helper is already running discovery for this data folder.'
                return False
            self._file = stream
        try:
            from app.discovery import ledger
            ledger.sync_files(self.root / 'work/discovery/local')
            for path in (self.root / 'private').glob('discovery*.json'):
                saved = read_json(path, {})
                job = saved.get('assignment', {}).get('job', {}).get('id')
                if job: ledger.release(job)
                match = re.fullmatch(r'discovery-(\d+)\.json', path.name)
                if job and match and self.worker_count <= int(match[1]) < 32:
                    # A lower configured count still acknowledges finished old
                    # slots or abandons interrupted ones, without claiming more.
                    slot = int(match[1])
                    sample = self.clients[0]
                    client = DiscoveryClient(sample.cloud, self.root, sample.busy, slot=slot, slots=slot+1,
                                             catalogs=sample.catalogs, upload_slots=sample.upload_slots)
                    client.retiring = True
                    self.retired.append(client)
            for client in self.clients + self.retired:
                client.saved = read_json(client.path, {})
                client.start()
            return True
        except Exception:
            self.stop()
            raise

    def public_state(self):
        workers = [client.public_state() for client in self.clients]
        running = sum(worker['running'] for worker in workers)
        enabled = any(worker['enabled'] for worker in workers)
        error = self.error or next((worker['error'] for worker in workers if worker['error']), '')
        message = (f'{running} of {self.worker_count} discovery workers running' if running else
                   next((worker['message'] for worker in workers if worker['enabled']), workers[0]['message']))
        return {'enabled': enabled, 'running': bool(running), 'message': message, 'error': error,
                'worker_count': self.worker_count, 'running_count': running,
                'synced_count': sum(worker['synced_count'] for worker in workers) + sum(client.synced_count for client in self.retired),
                'workers': workers}

    def _release_lock(self):
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None

    def stop(self):
        clients = self.clients + self.retired
        for client in clients:
            client.stop_event.set()
        with ThreadPoolExecutor(max_workers=len(clients)) as pool:
            list(pool.map(lambda client: client.stop(), clients))
        pending = [client.thread for client in clients if client.thread and client.thread.is_alive()]
        if pending:
            # Outbound uploads can outlive the bounded stop. Preserve exclusive
            # ownership until those threads can no longer update retained state.
            def finish():
                for thread in pending: thread.join()
                self._release_lock()
            Thread(target=finish, name='local-discovery-shutdown', daemon=True).start()
        else:
            self._release_lock()
