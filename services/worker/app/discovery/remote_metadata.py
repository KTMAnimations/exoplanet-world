"""Resolve archive metadata on the server without blocking the supervisor."""
import logging
import time

from . import archive, ledger, remote, survey


def prepare_assignment(manager, response, payload):
    assigned = response.get('assignment')
    # Heartbeats must remain cheap, including while a slower archive is down.
    if not assigned or payload.job or not response.get('run'):
        return response
    job = assigned['job']
    if job.get('cache_rebuild_of') or not job.get('products') or not (job.get('survey') or job.get('combined_search')):
        return response
    snapshots = dict(job.get('archive_metadata', {}))
    for target in job['targets']:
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
        archive.atomic_json(manager.directory(current['owner'], current['id']) / 'job.json', current)
        return {**response, 'assignment': remote.assignment(current),
                'run': survey.enabled() and not payload.busy and not manager.stopping.is_set()}
