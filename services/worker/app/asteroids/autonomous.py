"""Unattended field searches by contributor devices: browser tabs and native helpers.

Each contributor (one browser, or one worker slot of a paired helper) owns a hidden
survey workspace under its account. Fields come from the shared plan with the
normal lease, lazy source, known-object and commit checks used for device
analysis. Unmatched tracks publish into the shared candidate queue with both
independent review slots open: a computer is never counted as a reviewer.
Nothing is submitted to the MPC and no result is called a discovery.

Storage: completed automatic fields keep receipts (URL, size, SHA-256) for every
public source; the FITS bytes themselves are retained only when the field has a
track that is not a secure catalog match. Workspaces rotate before the per-search
evidence limit, and an account-wide automatic budget plus a free-disk floor stop
new claims without deleting any saved evidence.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
import os
import re
import shutil
import threading
import time
from uuid import UUID, uuid5

from .archive import ArchiveError
from ..rubin.storage import atomic_json, now, read_json

KEY = re.compile(r'(browser-[a-f0-9]{16}|device-[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}-[0-9]{1,2})')
GIB = 1024 ** 3
WORKSPACE_BYTES = int(1.5 * GIB)  # Rotate below the 2 GiB per-search checkpoint.
MAX_CONTRIBUTORS = 48
FREE_FLOOR = 4 * GIB
IDLE_SECONDS = 300
RETRY_SECONDS = 60
FIELD_RETRY_SECONDS = 24 * 3600
LOG_ENTRIES = 400
STATUSES = ('unmatched', 'ambiguous', 'unchecked', 'catalog_match')
RECHECKS = 'autonomous-rechecks.json'


class Outdated(ArchiveError):
    """The contributor runs different scientific source than the server."""


def budget_bytes():
    value = os.environ.get('EXOPLANET_WORLD_ASTEROID_AUTONOMOUS_BYTES', os.environ.get('EXORELAY_ASTEROID_AUTONOMOUS_BYTES'))
    try:
        return max(GIB, int(value)) if value else 20 * GIB
    except ValueError:
        return 20 * GIB


def retains_sources(result):
    """Source bytes stay for any field whose tracks still need human or catalog work."""
    return any(t.get('catalog_status') != 'catalog_match' for t in (result or {}).get('tracks', []))


def size(path):
    total = 0
    for item in path.rglob('*'):
        try:
            if item.is_file() and not item.is_symlink(): total += item.stat().st_size
        except OSError:
            continue
    return total


class Autonomous:
    def __init__(self, manager):
        self.manager = manager
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='asteroid-autonomous')
        self.preparing = set()
        self.guard = threading.Lock()

    # Workspaces ---------------------------------------------------------

    def _index_path(self, owner):
        return self.manager.directory(owner) / 'autonomous.json'

    def _index(self, owner):
        return read_json(self._index_path(owner), {'version': 1, 'contributors': {}})

    @staticmethod
    def _job(owner, key, generation):
        return str(uuid5(UUID(str(owner)), f'asteroid-autonomous-v1:{key}:{generation}'))

    def _record(self, job, key, generation, runtime):
        return {'id': job, 'dataset': 'automatic-archive-survey', 'mode': 'images', 'execution': 'browser',
                'state': 'ready', 'message': 'Waiting for a field', 'created_at': now(),
                'autonomous': {'key': key, 'generation': generation, 'runtime': runtime},
                'survey': {'cursor': 0, 'searched': 0, 'failed': 0, 'known': 0, 'unchecked': 0,
                           'duplicates': 0, 'total': None, 'batch': 0}}

    def workspace(self, owner, key, runtime=None, *, create=True):
        if not KEY.fullmatch(key or ''):
            raise ArchiveError('Contributor not found')
        index = self._index(owner)
        entry = index['contributors'].get(key)
        if entry is None:
            if not create: raise ArchiveError('Contributor not found')
            if len(index['contributors']) >= MAX_CONTRIBUTORS:
                raise ArchiveError('This account already has the maximum number of automatic contributors')
            entry = {'generation': 0, 'jobs': [], 'bytes': {}, 'created_at': now()}
        job = self._job(owner, key, entry['generation'])
        path = self.manager.directory(owner, job)
        if not (path / 'job.json').exists():
            if not create: raise ArchiveError('Contributor not found')
            atomic_json(path / 'job.json', self._record(job, key, entry['generation'], runtime))
        if job not in entry['jobs']: entry['jobs'].append(job)
        if create:
            entry.update(seen_at=now(), **({'runtime': runtime} if runtime else {}))
            index['contributors'][key] = entry
            atomic_json(self._index_path(owner), index)
        return path, entry

    def _rotate(self, owner, key):
        index = self._index(owner)
        entry = index['contributors'][key]
        entry['generation'] += 1
        atomic_json(self._index_path(owner), index)
        return self.workspace(owner, key, entry.get('runtime'))

    def _measure(self, owner, key, path):
        index = self._index(owner)
        entry = index['contributors'].get(key)
        if entry is None: return 0
        value = size(path)
        entry.setdefault('bytes', {})[path.name] = value
        atomic_json(self._index_path(owner), index)
        return value

    def used_bytes(self):
        total = 0
        for file in self.manager.root.glob('*/autonomous.json'):
            for entry in (read_json(file, {}) or {}).get('contributors', {}).values():
                total += sum(int(v) for v in entry.get('bytes', {}).values())
        return total

    # Protocol -----------------------------------------------------------

    @staticmethod
    def _pending(path):
        work = read_json(path / 'device-work.json', {})
        if work and not work.get('committed') and not work.get('superseded') and work.get('target', {}).get('kind') == 'survey':
            return work
        return None

    def _supersede(self, path, work):
        atomic_json(path / 'device-work.json', {**work, 'superseded': True})

    def claim(self, owner, key, runtime, implementation=None):
        from .device import source_hashes
        from .reports import require_measurer
        require_measurer(self.manager, owner, 'searching automatically')
        if implementation is not None and implementation != source_hashes():
            raise Outdated('This helper runs a different asteroid science version. Download the updated helper.')
        manager = self.manager
        with manager.lock:
            path, _ = self.workspace(owner, key, runtime)
            work = self._pending(path)
            if work:
                try:
                    if work.get('implementation_sha256') != source_hashes():
                        raise ArchiveError('Scientific source changed')
                    manager.shared.heartbeat(path)
                    manager.shared.validate(path, work['shared_claim'])
                    return {'state': 'ready', 'packet': work}
                except (ArchiveError, KeyError):
                    manager.shared.release(path)
                    self._supersede(path, work)
            record = read_json(path / 'job.json')
            with self.guard:
                busy = path in self.preparing
            if busy or record['state'] in {'queued', 'running'}:
                return {'state': 'preparing', 'message': record.get('message') or 'Choosing a public field'}
            retry = record.get('retry_at') or 0
            if retry > time.time():
                return {'state': 'waiting', 'message': record['message'], 'retry_after': max(1, round(retry - time.time()))}
            if shutil.disk_usage(manager.root).free < FREE_FLOOR or self.used_bytes() >= budget_bytes():
                manager._update(path, state='ready', message='Automatic search paused at the storage limit; saved evidence is retained',
                                retry_at=time.time() + IDLE_SECONDS)
                return {'state': 'waiting', 'message': 'Automatic search paused at the storage limit', 'retry_after': IDLE_SECONDS}
            if self._measure(owner, key, path) >= WORKSPACE_BYTES:
                path, _ = self._rotate(owner, key)
                record = read_json(path / 'job.json')
            cursor = record['survey']['cursor']
            manager._update(path, state='running', message='Choosing a public field', retry_at=None,
                            device_target={'kind': 'survey', 'index': cursor}, device_stream=True,
                            device_discovery=True, device_visual=False)
            with self.guard:
                self.preparing.add(path)
        self.pool.submit(self._prepare, owner, key, path)
        return {'state': 'preparing', 'message': 'Choosing a public field'}

    def _prepare(self, owner, key, path):
        from .device import prepare, skip
        from .manager import Cancelled
        manager = self.manager
        before = read_json(path / 'job.json', {}).get('shared_claim')
        try:
            prepare(manager, path)
            with manager.lock:
                if read_json(path / 'job.json')['state'] == 'running':
                    manager._update(path, state='ready', message='Field ready')
        except Cancelled:
            with manager.lock: manager._update(path, state='ready', message='Stopped')
        except Exception as exc:
            message = str(exc) if isinstance(exc, ArchiveError) else 'Archive planning failed; retrying shortly'
            if not isinstance(exc, ArchiveError):
                logging.getLogger(__name__).exception('Automatic asteroid field preparation failed')
            with manager.lock:
                record = read_json(path / 'job.json')
                claimed = record.get('shared_claim') and record.get('shared_claim') != before
                manager._update(path, state='ready')
                if claimed and not isinstance(exc, ArchiveError):
                    # A fault here says nothing about the field: return it for a later retry.
                    skip(manager, path, message, retry_seconds=3600)
                    manager._update(path, message=message, retry_at=time.time() + RETRY_SECONDS)
                elif claimed:
                    # The field itself could not supply a usable sequence; record
                    # it and move on. Not a negative search result.
                    try:
                        skip(manager, path, message, retry_seconds=FIELD_RETRY_SECONDS, reporter=key)
                        self._log(path, {'state': 'failed', 'reason': message, 'stage': 'archive'})
                        manager._update(path, message=message, retry_at=time.time() + 2)
                    except ArchiveError:
                        manager.shared.release(path, failed=True)
                        manager._update(path, message=message, retry_at=time.time() + RETRY_SECONDS)
                else:
                    wait = IDLE_SECONDS if 'reserved or completed' in message or 'No additional' in message else RETRY_SECONDS
                    manager._update(path, message=message, retry_at=time.time() + wait)
        finally:
            with self.guard:
                self.preparing.discard(path)

    def _locate(self, owner, key, packet_id):
        from .device import packet
        index = self._index(owner)
        entry = index['contributors'].get(key) if KEY.fullmatch(key or '') else None
        if not entry: raise ArchiveError('Contributor not found')
        for job in reversed(entry.get('jobs', [])):
            path = self.manager.directory(owner, job)
            try:
                return path, packet(path, packet_id)
            except ArchiveError:
                continue
        raise ArchiveError('Device field not found')

    def directory(self, owner, key, packet_id):
        return self._locate(owner, key, packet_id)[0]

    def heartbeat(self, owner, key):
        with self.manager.lock:
            path, _ = self.workspace(owner, key, create=False)
            work = self._pending(path)
            if not work: raise ArchiveError('This field reservation expired. Load another field.')
            self.manager.shared.heartbeat(path)
            return {'state': 'ready', 'packet_id': work['id']}

    def release(self, owner, key):
        with self.manager.lock:
            try:
                path, _ = self.workspace(owner, key, create=False)
            except ArchiveError:
                return {'released': False}
            work = self._pending(path)
            if work:
                self.manager.shared.release(path)
                self._supersede(path, work)
            self.manager._update(path, state='ready', message='Stopped', retry_at=None)
            return {'released': bool(work)}

    def result(self, owner, key, packet_id, submission, timing=None):
        from .device import commit
        manager = self.manager
        with manager.lock:
            path, work = self._locate(owner, key, packet_id)
            if work['target']['kind'] != 'survey': raise ArchiveError('Device field not found')
            commit(manager, path, packet_id, submission)
            index = work['target']['index']
            saved = read_json(path / 'fields' / f'{index:04d}' / 'result.json', {})
            counts = {status: sum(t.get('catalog_status') == status for t in saved.get('tracks', [])) for status in STATUSES}
            released = self._release_inputs(path, index) if not retains_sources(saved) else 0
            if counts['ambiguous']: self._queue_recheck(path, index)
            outcome = {'state': 'searched', 'tracks': counts, 'detections': saved.get('detections', 0),
                       'inputs_released_bytes': released}
            self._log(path, {**outcome, 'search': work['search'], 'packet': packet_id, 'field': index, **self._timing(timing)})
            self._measure(owner, key, path)
            manager._update(path, message=self._message(counts))
            return {**outcome, 'search': work['search']}

    def failure(self, owner, key, packet_id, packet_sha256, message, kind, manifest, timing=None):
        from .device import skip
        manager = self.manager
        with manager.lock:
            path, work = self._locate(owner, key, packet_id)
            if work['sha256'] != packet_sha256: raise ArchiveError('Source field changed')
            current = self._pending(path)
            if not current or current['id'] != packet_id:
                return {'recorded': False}
            atomic_json(path / 'device' / packet_id / 'failure.json', {'packet_sha256': packet_sha256, 'message': message, 'kind': kind,
                        'field_manifest': manifest, 'execution': 'browser', 'saved_at': now()})
            manager._update(path, state='ready')
            deterministic = kind == 'field'
            skip(manager, path, message, retry_seconds=FIELD_RETRY_SECONDS if deterministic else 3600,
                 reporter=key if deterministic else None)
            index = work['target']['index']
            self._release_inputs(path, index)
            self._log(path, {'state': 'failed', 'reason': message, 'stage': kind, 'search': work['search'], 'packet': packet_id, **self._timing(timing)})
            self._measure(owner, key, path)
            return {'recorded': True}

    @staticmethod
    def _timing(timing):
        if not isinstance(timing, dict): return {}
        clean = {}
        for name in ('seconds', 'startup_seconds', 'download_seconds', 'analysis_seconds', 'catalog_seconds', 'upload_seconds'):
            value = timing.get(name)
            if isinstance(value, (int, float)) and 0 <= value < 86400: clean[name] = round(float(value), 3)
        return {'timing': clean} if clean else {}

    @staticmethod
    def _message(counts):
        if counts['unmatched']:
            return f"{counts['unmatched']} unmatched track{'' if counts['unmatched'] == 1 else 's'} sent for review"
        if counts['catalog_match']:
            return f"{counts['catalog_match']} known object{'' if counts['catalog_match'] == 1 else 's'} matched"
        return 'Field searched'

    # JPL rechecks --------------------------------------------------------

    @staticmethod
    def _queue_recheck(path, index):
        # findings.pending_rechecks reads only queued fields, not every result.
        queue = read_json(path / RECHECKS, {'fields': []})
        if index not in queue['fields']:
            queue['fields'].append(index); atomic_json(path / RECHECKS, queue)

    def rechecked(self, path, index):
        """Apply a saved JPL decision to an automatic field. Caller holds manager.lock.

        Tracks JPL clears join the shared review queue with both slots open, as
        at commit; counts, retained copies and stored inputs follow the new labels.
        """
        from .shared import field_key
        directory = path / 'fields' / f'{index:04d}'
        saved = read_json(directory / 'result.json', {}) or {}
        tracks = saved.get('tracks', [])
        shared = self.manager.shared
        with shared.transaction() as state:
            for track in tracks:
                if track.get('catalog_status') == 'unmatched' and not track.get('shared_id'):
                    candidate = shared._candidate(state, path, track, directory / track['id'])
                    if candidate: track['shared_id'] = candidate['id']
        atomic_json(directory / 'result.json', saved)
        counts = {status: sum(t.get('catalog_status') == status for t in tracks) for status in STATUSES}
        log = read_json(path / 'autonomous-log.json', {'entries': []})
        entry = next((e for e in reversed(log['entries']) if e.get('state') == 'searched' and e.get('field') == index), None)
        released = 0 if retains_sources(saved) else self._release_inputs(path, index)
        if entry:
            entry.update(tracks=counts, rechecked_at=now(), inputs_released_bytes=entry.get('inputs_released_bytes', 0) + released)
            atomic_json(path / 'autonomous-log.json', log)
            folder = shared.root / 'fields' / field_key(entry['search'])
            retained = read_json(folder / 'result.json')
            if retained and retained.get('device_packet_sha256') == saved.get('device_packet_sha256'):
                retained['tracks'] = tracks
                if not retains_sources(saved):
                    for item in retained.get('source_files', []):
                        stored = shared.root / item['stored_path'] if item.get('stored_path') else None
                        if stored and stored.parent == folder / 'sources' and stored.is_file() and not stored.is_symlink(): stored.unlink()
                        item.update(stored_path=None, retained=False)
                atomic_json(folder / 'result.json', retained)
        waiting = any(t.get('catalog_status') == 'ambiguous' and (t.get('jpl_check') or {}).get('state') not in {'complete', 'skipped'} for t in tracks)
        queue = read_json(path / RECHECKS, {'fields': []})
        if not waiting and index in queue['fields']:
            queue['fields'].remove(index); atomic_json(path / RECHECKS, queue)
        return counts

    def _release_inputs(self, path, index):
        """Remove this workspace's copy of public inputs; receipts remain."""
        released = 0
        for item in (path / 'fields' / f'{index:04d}' / 'fields').glob('*.fits.gz'):
            if item.is_file() and not item.is_symlink():
                released += item.stat().st_size
                item.unlink()
        if released:
            atomic_json(path / 'fields' / f'{index:04d}' / 'inputs-released.json',
                        {'bytes': released, 'released_at': now(),
                         'reason': 'Public archive inputs are re-fetchable by URL and checksum; no reviewable track needed them.'})
        return released

    def _log(self, path, entry):
        file = path / 'autonomous-log.json'
        log = read_json(file, {'entries': []})
        log['entries'] = (log['entries'] + [{**entry, 'recorded_at': now()}])[-LOG_ENTRIES:]
        atomic_json(file, log)

    # Status -------------------------------------------------------------

    def summary(self, owner):
        index = self._index(owner)
        totals = {'fields': 0, 'failed': 0, 'unmatched': 0, 'ambiguous': 0, 'unchecked': 0, 'catalog_match': 0, 'detections': 0}
        contributors, recent = [], []
        for key, entry in index['contributors'].items():
            item = {'key': key, 'runtime': entry.get('runtime'), 'seen_at': entry.get('seen_at'), 'fields': 0, 'failed': 0,
                    'unmatched': 0, 'catalog_match': 0, 'seconds': [], 'state': 'idle', 'message': ''}
            for job in entry.get('jobs', []):
                path = self.manager.directory(owner, job)
                record = read_json(path / 'job.json') or {}
                for log in (read_json(path / 'autonomous-log.json', {}) or {}).get('entries', []):
                    if log['state'] == 'searched':
                        item['fields'] += 1
                        for status in STATUSES: totals[status] += log['tracks'].get(status, 0)
                        item['unmatched'] += log['tracks'].get('unmatched', 0)
                        item['catalog_match'] += log['tracks'].get('catalog_match', 0)
                        totals['detections'] += log.get('detections', 0)
                        if 'seconds' in log.get('timing', {}): item['seconds'].append(log['timing']['seconds'])
                    else:
                        item['failed'] += 1
                    recent.append({**{k: log.get(k) for k in ('state', 'tracks', 'reason', 'recorded_at', 'timing')},
                                   'search': {k: (log.get('search') or {}).get(k) for k in ('date', 'ra', 'dec')} if log.get('search') else None,
                                   'runtime': entry.get('runtime'), 'contributor': key})
                if job == entry['jobs'][-1]:
                    work = self._pending(path)
                    item['state'] = 'field' if work else record.get('state', 'idle')
                    item['message'] = record.get('message', '')
                    item['current'] = {k: work['search'][k] for k in ('date', 'ra', 'dec')} if work else None
            totals['fields'] += item['fields']; totals['failed'] += item['failed']
            seconds = sorted(item.pop('seconds'))
            item['median_seconds'] = seconds[len(seconds) // 2] if seconds else None
            contributors.append(item)
        recent.sort(key=lambda r: r.get('recorded_at') or '', reverse=True)
        registry = read_json(self.manager.shared.root / 'registry.json', {}) or {}
        fields = registry.get('fields', {}).values()
        waiting = sum(1 for c in registry.get('candidates', {}).values()
                      if len([r for r in c.get('reviews', {}).values() if r.get('decision') != 'unreviewed']) < 2)
        return {'totals': totals, 'contributors': sorted(contributors, key=lambda c: c.get('seen_at') or '', reverse=True),
                'recent': recent[:20], 'survey': {'complete': sum(1 for f in fields if f.get('complete')),
                'automatic': sum(1 for f in fields if f.get('automatic')), 'planned': len(registry.get('fields', {})),
                'candidates_waiting': waiting}, 'storage': {'used_bytes': self.used_bytes(), 'budget_bytes': budget_bytes()}}
