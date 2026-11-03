"""One row per asteroid across every run and reviewer, from active findings only.

Objects are derived when read. Known asteroids merge by catalog identity; other
tracks merge only within one run, where measured positions can be compared.
"""
import re
import statistics

from . import findings, runs
from .archive import ArchiveError
from ..rubin.storage import read_json

KEY = re.compile(r'(known|track|flag)-[A-Za-z0-9_.-]{1,60}')
STATUS = {'catalog_match': 'known', 'unmatched': 'unidentified', 'ambiguous': 'uncertain', 'unchecked': 'unchecked'}


def slug(value):
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', str(value))


def _rows(manager, owner):
    rows = []
    with manager.lock:
        for path, work in runs.packets(manager):
            try: run = runs.identity(work)
            except (KeyError, TypeError): continue
            for flag in runs.decisions(path, work):
                try: rows.append((path.parent.name == owner, run, work, findings.present(path, flag), path.parent.name))
                except ArchiveError: continue
    for file in manager.root.glob('*/*/ztf-findings/*.json'):
        record = read_json(file)
        if not record or record.get('decision') not in {'keep', 'unsure'} or not (record.get('result') or {}).get('track'): continue
        account = file.parents[2].name
        rows.append((account == owner, None, {'search': record['search'], 'source': 'ZTF', 'id': record['id'], 'job': file.parents[1].name}, record, account))
    # Rubin tile decisions live in each tile job's reviews; positions are Rubin catalog values from station X05.
    for file in manager.root.glob('*/*/job.json'):
        record = read_json(file) or {}
        if not record.get('rubin'): continue
        reviews = read_json(file.parent/'reviews.json', {})
        if not reviews: continue
        tracks = {t['id']: t for t in (read_json(file.parent/'result.json') or {}).get('tracks', [])}
        account = file.parents[1].name
        for track_id, review in reviews.items():
            track = tracks.get(track_id)
            if not track or review.get('decision') not in {'keep', 'unsure', 'artifact'}: continue
            flag = {'id': f'rubin-{track_id}', 'decision': review['decision'], 'observer_code': review.get('observer_code', ''), 'updated_at': review['updated_at'],
                    'state': 'ready', 'result': {'track': {'station': 'X05', **track}}}
            work = {'search': {k: record['rubin'][k] for k in ('date', 'ra', 'dec')}, 'source': 'Rubin', 'id': record['id'], 'job': record['id']}
            rows.append((account == owner, None, work, flag, account))
    return sorted(rows, key=lambda r: (r[3].get('created_at', r[3]['updated_at']), r[3]['id']))


def _median_mag(track):
    values = [o['mag'] for o in track['observations'] if o.get('mag') is not None]
    return statistics.median(values) if values else None


def _member(mine, run, work, flag, full):
    track = (flag.get('result') or {}).get('track')
    item = {'run_id': run, 'source': work.get('source', 'DECam'), 'search': {k: work['search'][k] for k in ('date', 'ra', 'dec')},
            'observer_code': flag['observer_code'], 'decision': flag['decision'], 'updated_at': flag['updated_at'],
            'state': flag['state'], 'mine': mine, **({'finding_id': flag['id']} if mine else {}), **({'ztf_job': work['job']} if mine and work.get('job') and work.get('source') == 'ZTF' else {}),
            **({'rubin_job': work['job'], 'track_id': track['id']} if mine and track and work.get('source') == 'Rubin' else {}),
            'station': ((flag.get('result') or {}).get('track') or {}).get('station', 'W84')}
    if full:
        # Positions on the run's frames: measured when a track exists, otherwise the reviewer's marks.
        item['marks'] = flag.get('measured_marks') or flag.get('marks') or []
    if track and full:
        check = track.get('known_object_check') or {}
        item.update({'observations': [{k: o.get(k) for k in ('exposure', 'date_utc', 'mjd_utc', 'ra', 'dec', 'uncertainty_arcsec', 'snr', 'mag', 'mag_uncertainty', 'band')} for o in track['observations']],
                     'rate_arcsec_hour': track.get('rate_arcsec_hour'), 'rms_arcsec': track.get('rms_arcsec'), 'span_minutes': track.get('span_minutes'),
                     'calibration': track.get('calibration'), 'catalog_status': track.get('catalog_status'), 'identities': check.get('identities'), 'summary': check.get('summary'),
                     'reason': (flag.get('result') or {}).get('reason')})
    return item


def groups(manager, owner):
    objects = []
    for mine, run, work, flag, account in _rows(manager, owner):
        track = (flag.get('result') or {}).get('track')
        if not track:
            # Measurements still pending exist only for their reviewer.
            if mine and flag['decision'] in {'keep', 'unsure'}:
                objects.append({'key': 'flag-' + flag['id'], 'name': None, 'status': 'pending', 'track': None, 'run': run, 'members': [(mine, run, work, flag, account)]})
            continue
        known = track.get('catalog_status') == 'catalog_match' and track.get('catalog_id')
        key = 'known-' + slug(track['catalog_id']) if known else None
        match = next((o for o in objects if o['track'] and ((key and o['key'] == key) or (not key and run and o['run'] == run and findings.same_track(o['track'], track)))), None)
        if match:
            match['members'].append((mine, run, work, flag, account))
            continue
        if flag['decision'] == 'artifact': continue  # A lone No is not an object.
        objects.append({'key': key or 'track-' + track['id'], 'name': track.get('catalog_name') if known else None,
                        'status': STATUS.get(track.get('catalog_status'), 'unchecked'), 'track': track, 'run': run, 'members': [(mine, run, work, flag, account)]})
    return objects


def _summary(group):
    members = group['members']
    tracks = [m[3]['result']['track'] for m in members if (m[3].get('result') or {}).get('track')]
    mags = [v for v in (_median_mag(t) for t in tracks) if v is not None]
    return {'key': group['key'], 'name': group['name'], 'status': group['status'],
            'nights': sorted({m[2]['search']['date'] for m in members}), 'sources': sorted({m[2].get('source', 'DECam') for m in members}),
            'mag': statistics.median(mags) if mags else None, 'bands': sorted({b for t in tracks for b in (t.get('calibration') or {}).get('bands') or []}),
            'updated_at': max(m[3]['updated_at'] for m in members), 'observers': sorted({m[3]['observer_code'] for m in members}),
            'votes': {d: sum(m[3]['decision'] == d for m in members) for d in ('keep', 'unsure', 'artifact')},
            'mine': any(m[0] for m in members), 'runs': sorted({m[1] for m in members if m[1]}),
            'finding_id': next((m[3]['id'] for m in members if m[0] and m[1]), None), 'run_id': next((m[1] for m in members if m[0] and m[1]), next((m[1] for m in members if m[1]), None))}


def listing(manager, owner):
    return sorted((_summary(g) for g in groups(manager, owner)), key=lambda o: (o['updated_at'], o['key']), reverse=True)


def detail(manager, owner, key):
    if not KEY.fullmatch(key): raise ArchiveError('Object not found')
    group = next((g for g in groups(manager, owner) if g['key'] == key), None)
    if not group: raise ArchiveError('Object not found')
    return {**_summary(group), 'members': [_member(*m[:4], True) for m in group['members']]}
