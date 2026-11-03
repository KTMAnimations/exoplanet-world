"""MPC readiness, approvals and submission batches for measured asteroids.

Nothing here contacts the MPC's submission service. The only outbound call
looks up an asteroid's existing MPC observations to avoid resubmitting them.
"""
import os
import re
import secrets
from datetime import datetime, timezone

import requests

from . import objects
from .archive import ArchiveError
from ..rubin.storage import atomic_json, read_json, now

MPC_OBSERVATIONS = 'https://data.minorplanetcenter.net/api/get-obs'
STATION = 'W84'
SAME_EXPOSURE_SECONDS = 90
REVIEWS_NEEDED = 2
NAME = re.compile(r"[^\W\d_][\w .'\-]{1,79}")
BATCH = re.compile(r'[a-f0-9]{12}')


def admins():
    return {a.strip() for a in os.environ.get('EXOPLANET_WORLD_ASTEROID_ADMINS', '').split(',') if a.strip()}


def require_admin(owner):
    if owner not in admins(): raise ArchiveError('Only an administrator can do this')


def root(manager):
    return manager.shared.root/'reports'


def measurer(manager, owner):
    return read_json(manager.directory(owner)/'measurer.json')


def require_measurer(manager, owner, activity='loading fields'):
    if not measurer(manager, owner): raise ArchiveError(f'Set your name in Reports before {activity}')


def save_measurer(manager, owner, name, consent, observer_code):
    name = ' '.join(str(name).split())
    if not NAME.fullmatch(name): raise ArchiveError('Enter your name as it should appear in MPC records')
    if not consent: raise ArchiveError('Agree to your name appearing in MPC submissions to continue')
    value = {'name': name, 'observer_code': observer_code, 'consent_at': now()}
    atomic_json(manager.directory(owner)/'measurer.json', value)
    return value


def chosen(group):
    """The measurement a batch would carry: the earliest Yes with a complete track."""
    return next((m for m in group['members'] if m[3]['decision'] == 'keep' and (m[3].get('result') or {}).get('track', {}).get('observations')), None)


def designation(group):
    track = group['track'] or {}
    return str(track['catalog_id']) if group['status'] == 'known' and track.get('catalog_id') else None


def _seconds(stamp):
    moment = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    return (moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment).timestamp()


def check(manager, owner, key):
    """Record whether W84 already reported this object at our exposure times."""
    require_admin(owner)
    group = next((g for g in objects.groups(manager, owner) if g['key'] == key), None)
    if not group: raise ArchiveError('Object not found')
    target, measurement = designation(group), chosen(group)
    if not target or not measurement:
        record = {'state': 'not_applicable', 'checked_at': now(), 'note': 'No catalog designation to look up' if not target else 'No accepted measurement'}
    else:
        try:
            response = requests.get(MPC_OBSERVATIONS, json={'desigs': [target], 'output_format': ['ADES_DF']}, timeout=(20, 120))
            response.raise_for_status()
            rows = response.json()[0].get('ADES_DF') or []
            ours = [_seconds(o['date_utc']) for o in measurement[3]['result']['track']['observations']]
            code = measurement[3]['result']['track'].get('station', STATION)
            station = [r for r in rows if r.get('stn') == code and r.get('obstime')]
            matches = sum(any(abs(_seconds(r['obstime']) - t) <= SAME_EXPOSURE_SECONDS for r in station) for t in ours)
            record = {'state': 'reported' if matches else 'clear', 'checked_at': now(), 'designation': target, 'station': code, 'mpc_observations': len(rows),
                      'station_observations': len(station), 'matching_exposures': matches, 'our_exposures': len(ours)}
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
            record = {'state': 'unavailable', 'checked_at': now(), 'designation': target, 'note': 'The MPC observation service did not answer; retry later'}
    atomic_json(root(manager)/'checks'/f'{key}.json', record)
    return record


def approve(manager, owner, key, approved):
    require_admin(owner)
    if not any(g['key'] == key for g in objects.groups(manager, owner)): raise ArchiveError('Object not found')
    path = root(manager)/'approvals'/f'{key}.json'
    if approved: atomic_json(path, {'approved_by': owner, 'approved_at': now()})
    elif path.exists(): path.unlink()
    return {'key': key, 'approved': approved}


def batches(manager):
    return sorted((read_json(p) for p in (root(manager)/'batches').glob('*.json')), key=lambda b: b['created_at'], reverse=True)


def batch(manager, identifier):
    if not BATCH.fullmatch(identifier): raise ArchiveError('Batch not found')
    value = read_json(root(manager)/'batches'/f'{identifier}.json')
    if not value: raise ArchiveError('Batch not found')
    return value


def _entry(manager, owner, group, approvals, checks, batched, names):
    summary = objects._summary(group)
    measurement = chosen(group)
    track = measurement[3]['result']['track'] if measurement else None
    calibration = (track or {}).get('calibration') or {}
    observations = (track or {}).get('observations') or []
    reviewers = {m[3]['observer_code'] for m in group['members'] if m[3]['decision'] == 'keep'}
    known = group['status'] == 'known'
    mpc = checks.get(group['key']) or {'state': 'unchecked' if known else 'not_applicable'}
    measurer_name = names.get(measurement[4]) if measurement else None
    approval = approvals.get(group['key'])
    in_batch = batched.get(group['key'])
    item = {**summary, 'station': (track or {}).get('station', STATION), 'reviews': {'yes': len(reviewers), 'needed': REVIEWS_NEEDED},
            'catalogs': bool(observations) and bool(calibration.get('astrometric_catalog')) and all(o.get('band') for o in observations),
            'magnitudes': bool(observations) and all(o.get('mag') is not None for o in observations),
            'mpc': mpc, 'names': bool(measurer_name), 'approval': approval, 'batch': in_batch}
    # Rubin tile positions are the observatory's own pipeline values under its station code, which Rubin reports
    # to the MPC itself; they stay listed for review and MPC checks but out of batches.
    rubin = bool(measurement) and measurement[2].get('source') == 'Rubin'
    item['status'] = ('already_reported' if mpc.get('state') == 'reported' else f"batch_{in_batch['state']}" if in_batch
                      else 'needs_measurement' if not measurement else 'rubin_held' if rubin else 'needs_review' if len(reviewers) < REVIEWS_NEEDED
                      else 'needs_calibration' if not (item['catalogs'] and item['magnitudes'])
                      else 'needs_mpc_check' if known and mpc.get('state') in {'unchecked', 'unavailable'}
                      else 'needs_names' if not measurer_name else 'needs_approval' if not approval else 'ready')
    return item


def listing(manager, owner):
    base = root(manager)
    approvals = {p.stem: read_json(p) for p in (base/'approvals').glob('*.json')}
    checks = {p.stem: read_json(p) for p in (base/'checks').glob('*.json')}
    saved = batches(manager)
    batched = {key: {'id': b['id'], 'state': b['state']} for b in saved if b['state'] != 'reopened' for key in b['objects']}
    groups = [g for g in objects.groups(manager, owner) if g['track']]
    names = {m[4]: (measurer(manager, m[4]) or {}).get('name') for g in groups for m in g['members']}
    return {'admin': owner in admins(), 'measurer': measurer(manager, owner),
            'items': [_entry(manager, owner, g, approvals, checks, batched, names) for g in groups], 'batches': saved}


def create_batch(manager, owner):
    require_admin(owner)
    report = listing(manager, owner)
    ready = [item['key'] for item in report['items'] if item['status'] == 'ready']
    if not ready: raise ArchiveError('No approved measurements are ready for a batch')
    groups = {g['key']: g for g in objects.groups(manager, owner)}
    observers = sorted({name for key in ready for name in ((chosen(groups[key])[3]['result']['track'].get('calibration') or {}).get('observers') or [])})
    value = {'id': secrets.token_hex(6), 'created_at': now(), 'created_by': owner, 'objects': ready, 'state': 'draft',
             'observers': observers, 'submitter': (report['measurer'] or {}).get('name'), 'submission_id': None, 'submitted_at': None, 'history': []}
    atomic_json(root(manager)/'batches'/f"{value['id']}.json", value)
    return value


def update_batch(manager, owner, identifier, action, submission_id=None, observers=None, submitter=None):
    require_admin(owner)
    value = batch(manager, identifier)
    stamp = now()
    if action == 'update':
        if observers is not None: value['observers'] = [' '.join(o.split()) for o in observers if o.strip()]
        if submitter is not None: value['submitter'] = ' '.join(submitter.split()) or None
    elif action == 'submitted':
        if value['state'] not in {'draft'}: raise ArchiveError('Only a draft batch can be marked submitted')
        if not submission_id: raise ArchiveError('Enter the Submission-ID the MPC returned')
        value.update(state='submitted', submission_id=submission_id, submitted_at=stamp)
    elif action in {'accepted', 'rejected'}:
        if value['state'] != 'submitted': raise ArchiveError('Mark the batch submitted first')
        value['state'] = action
    elif action == 'reopen':
        if value['state'] == 'accepted': raise ArchiveError('An accepted batch stays on record')
        value['state'] = 'reopened'
    else: raise ArchiveError('Unknown batch action')
    value['history'].append({'action': action, 'at': stamp, 'by': owner})
    atomic_json(root(manager)/'batches'/f'{identifier}.json', value)
    return value


def batch_entries(manager, owner, identifier):
    """What an ADES file for this batch carries, from current measurements."""
    value = batch(manager, identifier)
    groups = {g['key']: g for g in objects.groups(manager, owner)}
    entries = []
    for key in value['objects']:
        group = groups.get(key)
        measurement = chosen(group) if group else None
        if not measurement: raise ArchiveError(f'A measurement in batch {identifier} is no longer available')
        name = (measurer(manager, measurement[4]) or {}).get('name')
        if not name: raise ArchiveError('A measurer in this batch has not given a name')
        track = measurement[3]['result']['track']
        entries.append({'key': key, 'designation': designation(group), 'track_id': track['id'], 'observations': track['observations'],
                        'calibration': track.get('calibration') or {}, 'measurer': name, 'station': track.get('station', STATION)})
    return value, entries
