"""Bounded archive preparation outside the HTTP request pool and supervisor."""
from concurrent.futures import ThreadPoolExecutor
import logging
from threading import Lock
import time

from . import archive, ledger, remote, survey


def needs_metadata(response, payload):
    assigned = response.get('assignment')
    # Heartbeats must remain cheap, including while a slower archive is down.
    if not assigned or payload.job or not response.get('run'):
        return False
    job = assigned['job']
    if job.get('cache_rebuild_of') or not job.get('products') or not (job.get('survey') or job.get('combined_search')):
        return False
    return (job.get('archive_metadata_attempt') != assigned['attempt']
            and any(archive.snapshot_host_products(job.get('archive_metadata', {}).get(target),
                                                   target, job['source']) is None
                    for target in job['targets']))


class AssignmentMetadata:
    """At most two lookups, deduplicated by attempt; polls never wait for MAST."""
    def __init__(self):
        self.lock = Lock()
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='discovery-metadata')
        self.jobs = {}
        self.closed = False

    def close(self):
        with self.lock:
            self.closed = True
            self.executor.shutdown(wait=False, cancel_futures=True)

    def request(self, manager, response, payload):
        if not needs_metadata(response, payload):
            return response
        assigned = response['assignment']
        key = (assigned['job']['id'], assigned['attempt'])
        with self.lock:
            already_preparing = key in self.jobs
            for previous, future in list(self.jobs.items()):
                if future.done():
                    del self.jobs[previous]
                    try:
                        future.result()
                    except Exception:
                        logging.exception('Discovery archive preparation failed')
            if not self.closed and not manager.stopping.is_set() and not already_preparing and len(self.jobs) < 2:
                self.jobs[key] = self.executor.submit(resolve_assignment, manager, response, payload)
        # The lease remains owned and each poll renews it. An idle helper has no
        # local assignment until preparation finishes, so it cannot start with
        # metadata that is still changing. Busy helpers bypass this path above.
        return {**response, 'assignment': None, 'run': False, 'poll_seconds': 2,
                'message': 'Preparing archive data'}


def prepare_assignment(manager, response, payload):
    return manager.assignment_metadata.request(manager, response, payload)


def resolve_assignment(manager, response, payload):
    assigned = response['assignment']
    job = assigned['job']
    snapshots = dict(job.get('archive_metadata', {}))
    deadline = time.monotonic() + 30
    for target in job['targets']:
        # Bound a multi-host job's optional preparation too. An in-flight
        # request retains the archive's network timeout; unprepared hosts keep
        # the ordinary helper lookup and explicit coverage errors.
        if manager.stopping.is_set() or time.monotonic() > deadline:
            break
        if archive.snapshot_host_products(snapshots.get(target), target, job['source']) is not None:
            continue
        try:
            snapshots[target] = archive.host_products_snapshot(target, job['source'], include_stars=True)
        except (archive.ArchiveError, ValueError, OSError):
            # Preserve the existing local lookup and its explicit coverage error.
            logging.exception('Server archive metadata unavailable for TIC %s', target)
    # Resolution can race pause, cancellation, expiry, or reassignment. Only the
    # still-current attempt may receive this metadata or a runnable response.
    with manager.lock:
        try:
            current = manager.read(ledger.SHARED_OWNER, job['id'])
        except FileNotFoundError:
            return {**response, 'assignment': None, 'run': False}
        execution = current.get('remote_execution', {})
        if (execution.get('attempt') != assigned['attempt']
                or execution.get('expires_at', 0) <= time.time()
                or current['state'] not in {'running', 'paused'}):
            return {**response, 'assignment': None, 'run': False}
        # A timed-out poll may still be resolving while its retry runs. Keep the
        # first valid snapshot published for this attempt so a later response
        # cannot change provenance underneath a helper that already started.
        retained = dict(current.get('archive_metadata', {}))
        for target, snapshot in snapshots.items():
            if archive.snapshot_host_products(retained.get(target), target, current['source']) is None:
                retained[target] = snapshot
        current['archive_metadata'] = retained
        if any(archive.snapshot_host_products(retained.get(target), target, current['source']) is None
               for target in current['targets']):
            # Failed optional lookups must not restart on every idle poll. The
            # helper can now use its normal archive fallback for this attempt.
            current['archive_metadata_attempt'] = assigned['attempt']
        archive.atomic_json(manager.directory(current['owner'], current['id']) / 'job.json', current)
        return {**response, 'assignment': remote.assignment(current),
                'run': survey.enabled() and not payload.busy and not manager.stopping.is_set()}
