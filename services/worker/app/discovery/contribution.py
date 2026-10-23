"""Anonymous, bounded browser executors; scientific results remain private.

The authenticated web proxy supplies the signed contributor identity. This
module never authenticates site accounts or returns reports, assessments or
candidate flags. Every assignment is fenced by a unique attempt and instance.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import secrets
import shutil
import time
from threading import Thread
from uuid import UUID, uuid4

from . import ledger, remote, survey
from .archive import atomic_json, root
from .contribution_science import prepare_inputs, checksum, validate_trace, traces_agree
from .limits import CapacityError, check_capacity, JOB_BYTES, EVIDENCE_BYTES
from .remote_bundle import protocol as native_protocol

LEASE_SECONDS = 180
POLL_SECONDS = 10
REPLICA_SECONDS = 180
MAX_ONLINE = 64
RESERVATION_BYTES = 128 * 1024**2


def protocol():
    return native_protocol()['source_sha256']


def peer_path(identifier):
    return root() / 'contributors' / f'{UUID(str(identifier))}.json'


def read_peer(identifier):
    path = peer_path(identifier)
    return json.loads(path.read_text()) if path.is_file() else {
        'id': str(identifier), 'active': False, 'ready': False, 'submitted': 0,
        'sequence': -1, 'last_seen_at': 0, 'instance': None, 'job': None}


def online_peers():
    index = root() / 'contributors-active.json'
    if index.is_file():
        values = json.loads(index.read_text())
    else:
        # One-time recovery of the bounded live index, not a per-heartbeat walk.
        values = {peer['id']: {key: peer.get(key) for key in ('active','ready','last_seen_at')}
                  for path in (root() / 'contributors').glob('*.json')
                  if (peer := json.loads(path.read_text())).get('active')}
    return {identifier: peer for identifier, peer in values.items()
            if peer.get('active') and peer.get('last_seen_at', 0) > time.time() - 45}


def save_peer(peer):
    atomic_json(peer_path(peer['id']), peer)
    online = online_peers()
    if peer['active']:
        online[peer['id']] = {key: peer.get(key) for key in ('active','ready','last_seen_at')}
    else:
        online.pop(peer['id'], None)
    atomic_json(root() / 'contributors-active.json', online)


def capacity():
    return min(16, sum(bool(peer.get('ready')) for peer in online_peers().values()))


class Contributions:
    def __init__(self, manager):
        self.manager = manager
        self.preparing = {}
        self.closed = False

    def start(self):
        self.closed = False

    def close(self):
        self.closed = True

    def directory(self, job):
        return self.manager.directory(ledger.SHARED_OWNER, job)

    def read_job(self, job):
        return self.manager.read(ledger.SHARED_OWNER, job)

    def recover(self):
        """Replay only pending publications; never scan all survey history."""
        for path in (root() / 'contribution-publications').glob('*.json'):
            saved = json.loads(path.read_text())
            job = saved['job']
            directory = self.directory(job['id'])
            atomic_json(directory / 'browser-proposals.json', saved['proposals'])
            atomic_json(directory / 'job.json', job)
            ledger.release(job['id'])
            peer = read_peer(saved['peer'])
            peer['submitted'] = max(peer.get('submitted', 0), saved['submitted'])
            if peer.get('job') == job['id'] and peer.get('instance') == saved['instance']:
                peer['job'] = None
            save_peer(peer)
            path.unlink()

    @staticmethod
    def owns(job, peer, instance, attempt=None):
        execution = job.get('remote_execution', {})
        return execution.get('kind') == 'browser' and execution.get('owner') == str(peer) \
            and execution.get('device') == str(instance) and (attempt is None or execution.get('attempt') == str(attempt))

    def release(self, peer):
        if peer.get('job'):
            try:
                job = self.read_job(peer['job'])
                if self.owns(job, peer['id'], peer['instance']):
                    job.pop('remote_execution')
                    job.update(state='queued', progress=0, message='Browser disconnected; waiting for an executor')
                    atomic_json(self.directory(job['id']) / 'job.json', job)
                    ledger.release(job['id'])
            except FileNotFoundError:
                pass
        peer['job'] = None

    def status(self, identifier, *, instance=None):
        peer = read_peer(identifier)
        state, assignment = ('waiting' if peer['active'] else 'idle'), None
        if instance and peer.get('instance') != str(instance) and peer['active']:
            state = 'another-tab'
        elif peer.get('job'):
            try:
                job = self.read_job(peer['job'])
                execution = job.get('remote_execution', {})
                if self.owns(job, identifier, peer['instance']) and execution['expires_at'] > time.time():
                    state = 'preparing' if execution.get('phase') == 'preparing' else 'working'
                    if state == 'working':
                        assignment = {'id': job['id'], 'attempt': execution['attempt'],
                                      'input_sha256': job['browser_inputs']['sha256'],
                                      'input_bytes': job['browser_inputs']['bytes'],
                                      'protocol': execution['protocol']['source_sha256']}
                else:
                    peer['job'] = None
            except FileNotFoundError:
                peer['job'] = None
        elif peer['active'] and not peer['ready']:
            state = 'loading'
        if peer['active'] and not survey.enabled():
            state, assignment = 'survey-paused', None
        elif peer['active'] and peer.get('error'):
            state, assignment = 'update-required', None
        return {'state': state, 'submitted': peer['submitted'], 'assignment': assignment,
                'poll_seconds': POLL_SECONDS, 'message': peer.get('error', '')}

    def _prepare(self, job, attempt):
        directory = self.directory(job['id'])
        temporary = directory / f'.browser-inputs-{attempt}'
        temporary.mkdir(exist_ok=True)
        try:
            inputs = prepare_inputs(temporary, job)
            with self.manager.lock:
                current = self.read_job(job['id'])
                if current.get('remote_execution', {}).get('attempt') != attempt or self.manager.stopping.is_set():
                    return
                (temporary / 'browser-inputs.npz').replace(directory / 'browser-inputs.npz')
                ledger.track_file(directory / 'browser-inputs.npz')
                ledger.reserve(job['id'], max(0, RESERVATION_BYTES-inputs['bytes']), EVIDENCE_BYTES)
                current['browser_inputs'] = inputs
                current['remote_execution']['phase'] = 'ready'
                atomic_json(directory / 'job.json', current)
        except Exception as error:
            import logging
            logging.exception('Could not prepare a public browser search')
            with self.manager.lock:
                current = self.read_job(job['id'])
                if current.get('remote_execution', {}).get('attempt') == attempt:
                    current.pop('remote_execution')
                    current.update(state='queued', browser_unavailable=True,
                                   message='Waiting for a native search executor')
                    atomic_json(directory / 'job.json', current)
                    ledger.release(job['id'])
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
            self.preparing.pop(attempt, None)

    def begin_prepare(self, job):
        attempt = job['remote_execution']['attempt']
        if not self.closed and attempt not in self.preparing and len(self.preparing) < 2:
            thread = Thread(target=self._prepare, args=(job, attempt), name='discovery-inputs', daemon=True)
            self.preparing[attempt] = thread
            thread.start()

    def poll(self, identifier, payload):
        """Called under manager.lock; only input preparation leaves that lock."""
        self.recover()
        remote.maintain(self.manager)
        peer = read_peer(identifier)
        instance, sequence, now = str(payload.instance), payload.sequence, time.time()
        if payload.action == 'start':
            if peer['active'] and peer.get('instance') != instance and not payload.takeover:
                return self.status(identifier, instance=instance)
            if peer.get('instance') != instance:
                self.release(peer)
                peer['sequence'] = -1
            if sequence <= peer['sequence']:
                return self.status(identifier, instance=instance)
            if not peer['active'] and len(online_peers()) >= MAX_ONLINE:
                raise CapacityError('Contribution slots are currently full. Retry shortly.')
            peer.update(active=True, instance=instance, error='')
        elif peer.get('instance') != instance or sequence <= peer['sequence']:
            return self.status(identifier, instance=instance)
        peer.update(sequence=sequence, last_seen_at=now)
        if payload.action == 'pause':
            self.release(peer)
            peer.update(active=False, ready=False)
            save_peer(peer)
            return self.status(identifier)
        if not peer['active']:
            return self.status(identifier)
        peer.update(ready=payload.ready, protocol=payload.protocol)
        if peer.get('job'):
            try:
                job = self.read_job(peer['job'])
                if self.owns(job, identifier, instance):
                    execution = job['remote_execution']
                    if execution.get('phase') == 'preparing' and execution['protocol']['source_sha256'] != protocol():
                        self.release(peer)
                        peer.update(ready=False, error='Reload this page to update the analysis tools.')
                        save_peer(peer)
                        return self.status(identifier, instance=instance)
                    execution['expires_at'] = now + LEASE_SECONDS
                    if str(payload.job or '') == job['id'] and str(payload.attempt or '') == execution['attempt']:
                        job.update(progress=payload.progress, message='Searching on a contributing browser')
                    atomic_json(self.directory(job['id']) / 'job.json', job)
                    ledger.heartbeat(job['id'], 'browser:' + str(identifier))
                    if execution.get('phase') == 'preparing':
                        self.begin_prepare(job)
                else:
                    peer['job'] = None
            except FileNotFoundError:
                peer['job'] = None
        if peer.get('ready') and peer.get('protocol') != protocol() and not peer.get('job'):
            peer.update(ready=False, error='Reload this page to update the analysis tools.')
        elif peer.get('ready'):
            peer['error'] = ''
        if peer['ready'] and not peer.get('job') and survey.enabled() and not self.manager.stopping.is_set():
            row = ledger.claim('browser:' + str(identifier), remote=True, browser=True, exclude_contributor=str(identifier))
            if row:
                job = row['data']
                try:
                    cached = self.directory(job['id']) / 'browser-inputs.npz'
                    ready = bool(job.get('browser_inputs') and cached.is_file() and checksum(cached) == job['browser_inputs']['sha256'])
                    if cached.is_file(): ledger.track_file(cached)
                    reserve = max(0, RESERVATION_BYTES-cached.stat().st_size) if ready else RESERVATION_BYTES
                    # Keep room for a native verifier so prepared inputs cannot
                    # fill the evidence budget and deadlock their own completion.
                    check_capacity(reserve+JOB_BYTES, job_id=job['id'])
                    ledger.reserve(job['id'], reserve, EVIDENCE_BYTES-JOB_BYTES)
                    if job.get('browser_submitted_count') and job.get('browser_protocol') != protocol():
                        job.update(browser_proposal=True, browser_audit=True, browser_replica_until=0)
                        atomic_json(self.directory(job['id']) / 'job.json', job)
                        ledger.release(job['id'])
                    else:
                        attempt = str(uuid4())
                        job.update(state='running', message='Preparing a browser contribution', progress=0,
                            remote_execution={'kind':'browser','owner':str(identifier),'device':instance,'name':'Contributing browser',
                                'attempt':attempt,'expires_at':now+LEASE_SECONDS,'phase':'ready' if ready else 'preparing',
                                'protocol':{'source_sha256':protocol()}})
                        job.setdefault('browser_challenge_seed', secrets.randbits(32))
                        job.setdefault('browser_audit', secrets.randbelow(20) == 0)
                        atomic_json(self.directory(job['id']) / 'job.json', job)
                        peer['job'] = job['id']
                        if not ready:
                            self.begin_prepare(job)
                except CapacityError:
                    ledger.release(job['id'])
                    save_peer(peer)
                    return self.status(identifier, instance=instance)
                except BaseException:
                    ledger.release(job['id'])
                    raise
        save_peer(peer)
        return self.status(identifier, instance=instance)

    def input(self, identifier, instance, job_id, attempt):
        job = self.read_job(job_id)
        if not self.owns(job, identifier, instance, attempt) or job['remote_execution']['expires_at'] <= time.time():
            raise ValueError('This assignment expired or was reassigned.')
        if job['remote_execution'].get('phase') != 'ready':
            raise ValueError('This assignment is still being prepared.')
        return self.directory(job_id) / 'browser-inputs.npz'

    def submit(self, identifier, instance, job_id, attempt, trace):
        self.recover()
        trace = validate_trace(trace)
        directory = self.directory(job_id)
        path = directory / 'browser-proposals.json'
        proposals = json.loads(path.read_text()) if path.exists() else []
        identity = {'peer': str(identifier), 'instance': str(instance), 'attempt': str(attempt)}
        prior = next((proposal for proposal in proposals if all(proposal.get(key) == value for key,value in identity.items())), None)
        if prior:
            if prior['trace'] != trace:
                raise ValueError('A different result was already submitted for this assignment.')
            return {'accepted': True}
        job = self.read_job(job_id)
        peer = read_peer(identifier)
        if not peer['active'] or peer.get('instance') != str(instance) or not self.owns(job, identifier, instance, attempt) \
                or job['remote_execution']['expires_at'] <= time.time():
            raise ValueError('This assignment expired or was reassigned.')
        if any(proposal['peer'] == str(identifier) for proposal in proposals):
            raise ValueError('Independent contribution requires another browser identity.')
        source = job['remote_execution']['protocol']['source_sha256']
        proposals.append({**identity, 'trace': trace, 'protocol': source, 'received_at': time.time()})
        job.pop('remote_execution')
        job.update(state='queued', progress=0, browser_submitted_count=len(proposals), browser_protocol=source,
                   contribution_peers=[proposal['peer'] for proposal in proposals],
                   message='Checking contributed search' if len(proposals) >= 2 else 'Waiting for an independent browser check')
        if len(proposals) >= 2 or not trace:
            job.update(browser_proposal=True, browser_replica_until=0,
                       browser_audit=job.get('browser_audit', False) or not trace or not traces_agree(proposals[0]['trace'], trace))
        else:
            job['browser_replica_until'] = time.time() + REPLICA_SECONDS
        journal = root() / 'contribution-publications' / f'{job_id}.json'
        atomic_json(journal, {'job':job,'proposals':proposals,'peer':str(identifier),'instance':str(instance),
                              'submitted':peer['submitted']+1})
        self.recover()
        return {'accepted': True}
