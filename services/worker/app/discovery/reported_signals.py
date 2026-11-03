"""Read-only catalog screening for the discovery inbox, including retained searches.

Catalog identity belongs to a signal, not its host. Searches and personal decisions
stay unchanged. Catalog refreshes run off the request thread and reuse the ordinary
shared snapshots, including their outage backoff and retained positive matches.
"""
from __future__ import annotations

from functools import lru_cache
import gzip
import hashlib
import json
import logging
import math
from pathlib import Path
import threading
import time

from . import archive
from .catalog_policy import evaluate_ephemeris_match

VERSION = 'reported-signals-1'
KEY = 'hunt-reported-signals:' + VERSION
KOI_QUERY = ('select kepoi_name,kepler_name,koi_disposition,koi_period,koi_period_err1,'
             'koi_time0bk,koi_time0bk_err1,koi_duration,ra,dec from cumulative')
K2_QUERY = ('select tic_id,epic_candname,disposition,pl_orbper,pl_orbpererr1,'
            'pl_tranmid,pl_tranmiderr1,pl_trandur,ra,dec from k2pandc')
KNOWN_FLAGS = {'known-planet', 'known-period', 'binary-period', 'eclipse-phase'}
_lock = threading.Lock()
_thread = None
_attempted = 0.
_prepared = None


def legacy_catalog(kind):
    """The complete Kepler KOI and K2 candidate tables, including false positives."""
    query = KOI_QUERY if kind == 'Kepler KOI' else K2_QUERY
    def load():
        content = archive.request_bytes('https://exoplanetarchive.ipac.caltech.edu/TAP/sync',
            params={'query': query, 'format': 'json'}, max_bytes=16 * 1024**2, timeout=45)
        records = json.loads(content)
        required = 'kepoi_name' if kind == 'Kepler KOI' else 'epic_candname'
        if not isinstance(records, list) or not records or any(required not in row for row in records):
            raise archive.ArchiveError(f'{kind} catalog schema changed.')
        rows = []
        for row in records:
            if kind == 'Kepler KOI':
                epoch = archive.number(row.get('koi_time0bk'))
                number, suffix = row['kepoi_name'][1:].split('.')
                rows.append({'source': kind, 'name': f'KOI-{int(number)}.{suffix}',
                    'period': archive.number(row.get('koi_period')), 'epoch': epoch + 2454833 if epoch is not None else None,
                    'period_error_days': archive.number(row.get('koi_period_err1')),
                    'epoch_error_days': archive.number(row.get('koi_time0bk_err1')),
                    'duration_hours': archive.number(row.get('koi_duration')), 'time_reference': 'BJD_TDB',
                    'disposition': row.get('koi_disposition'), 'ra': archive.number(row.get('ra')), 'dec': archive.number(row.get('dec'))})
            else:
                try:
                    tic = archive.tic_id(row['tic_id']) if row.get('tic_id') else None
                except ValueError:
                    tic = None
                epoch = archive.number(row.get('pl_tranmid'))
                epoch = epoch if epoch is not None and epoch > 2e6 else None
                duration = archive.number(row.get('pl_trandur'))
                rows.append({'tic': tic, 'source': kind, 'name': row['epic_candname'],
                    'period': archive.number(row.get('pl_orbper')), 'epoch': epoch,
                    'period_error_days': archive.number(row.get('pl_orbpererr1')),
                    'epoch_error_days': archive.number(row.get('pl_tranmiderr1')),
                    # k2pandc stores transit duration in days, unlike TOI/pscomppars.
                    'duration_hours': duration * 24 if duration is not None else None, 'time_reference': 'BJD',
                    'disposition': row.get('disposition'), 'ra': archive.number(row.get('ra')), 'dec': archive.number(row.get('dec'))})
        return {'rows': rows, 'provider': 'NASA Exoplanet Archive', 'query': query,
                'url': 'https://exoplanetarchive.ipac.caltech.edu/', 'sha256': hashlib.sha256(content).hexdigest()}
    return archive.catalog_snapshot(VERSION + ':' + kind, load)


def _load():
    from . import hunt
    rows, checks = [], []
    for source, load in [('Confirmed', archive.confirmed_catalog), ('TOI', archive.nasa_toi_catalog),
                         ('Kepler KOI', lambda: legacy_catalog('Kepler KOI')), ('K2', lambda: legacy_catalog('K2'))]:
        data = load()
        rows.extend({**row, 'source': row.get('source') or source} for row in data.get('rows', []))
        checks.append({'source': source, 'status': data.get('status', 'unavailable'), 'checked_at': data.get('checked_at')})
    exofop, coverage = archive.exofop_catalogs()
    rows.extend(exofop)
    checks.extend({k: check.get(k) for k in ('source', 'status', 'checked_at')} for check in coverage)
    # Existing catalog entries include both eclipse epochs. A different residual
    # signal at the same binary host is still eligible.
    try:
        binaries = hunt.catalogs()
        checks.append({'source': 'TESS eclipsing binaries', 'status': 'checked', 'checked_at': binaries['checked_at']})
    except (archive.ArchiveError, OSError, ValueError):
        binaries = {'binaries': {tic: entry for _, entries in hunt.cached_binaries() for tic, entry in entries.items()}}
        checks.append({'source': 'TESS eclipsing binaries', 'status': 'unavailable'})
    for tic, binary in binaries.get('binaries', {}).items():
        period, epoch = binary.get('period_days'), binary.get('epoch_btjd')
        if not period:
            continue
        phase = binary.get('secondary_phase')
        phase = .5 if phase is None or min(phase % 1, 1 - phase % 1) < .05 else phase
        for label, offset, width in [('primary', 0., binary.get('primary_width')), ('secondary', phase, binary.get('secondary_width') or binary.get('primary_width'))]:
            rows.append({'tic': tic, 'source': 'TESS eclipsing binaries', 'name': f'TIC {tic} {label} eclipse',
                'disposition': 'Eclipsing binary', 'period': period,
                'epoch': epoch + offset * period + 2457000 if epoch is not None else None,
                'duration_hours': (width or .05) * period * 24, 'time_reference': 'BJD'})
    # Published releases already indexed by the science pipeline are positive
    # evidence too. Missing optional releases cannot turn into a novelty claim.
    try:
        from .novelty import published_catalogs
        published, coverage = published_catalogs()
        rows.extend(published)
        checks.extend({**{k: check.get(k) for k in ('source', 'status', 'checked_at')}, 'optional': True} for check in coverage)
    except (archive.ArchiveError, OSError, ValueError):
        checks.append({'source': 'Published candidates', 'status': 'unavailable', 'optional': True})
    previous = snapshot(start=False)
    failed = {check['source'] for check in checks if check['status'] != 'checked'}
    rows.extend(row for row in previous.get('rows', []) if row.get('source') in failed)
    unique = {}
    for row in rows:
        key = tuple(row.get(field) for field in ('source', 'tic', 'name', 'period', 'epoch', 'ra', 'dec'))
        unique.setdefault(key, row)
    return {'version': VERSION, 'rows': list(unique.values()), 'checks': checks, 'checked_at': time.time(),
            'complete': all(check['status'] == 'checked' for check in checks if not check.get('optional'))}


def _refresh():
    try:
        data = _load()
        archive.trim_cache(reserve=len(json.dumps(data).encode()))
        archive.atomic_json(_path(), data)
    except Exception:
        logging.getLogger(__name__).exception('Discovery reported-signal catalogs could not refresh')


def _path():
    return archive.root() / 'cache' / (hashlib.sha256(KEY.encode()).hexdigest() + '.json')


def snapshot(*, start=True):
    """Read cached matches immediately; one background refresh handles all viewers."""
    global _thread, _attempted
    try:
        path = _path(); stat = path.stat()
        saved = archive._read_cached_json(str(path), stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        saved = {'rows': [], 'checks': [], 'complete': False}
    age = time.time() - saved.get('checked_at', 0)
    if start and age > (21600 if saved.get('complete') else 300):
        with _lock:
            if (_thread is None or not _thread.is_alive()) and time.time() - _attempted > 60:
                _attempted = time.time()
                _thread = threading.Thread(target=_refresh, name='discovery-catalog-checks', daemon=True)
                _thread.start()
    if age > 21600 and saved.get('complete'):
        return {**saved, 'complete': False}
    return saved


class CatalogIndex:
    def __init__(self, data):
        from scipy.spatial import cKDTree
        self.data, self.by_tic, self.positions = data, {}, {}
        sky = []
        for row in data.get('rows', []):
            if row.get('tic'):
                self.by_tic.setdefault(str(row['tic']), []).append(row)
                if row.get('ra') is not None and row.get('dec') is not None:
                    self.positions[str(row['tic'])] = (row['ra'], row['dec'])
            elif row.get('ra') is not None and row.get('dec') is not None:
                sky.append(row)
        self.sky = sky
        self.tree = cKDTree([self.vector(row['ra'], row['dec']) for row in sky]) if sky else None

    @staticmethod
    def vector(ra, dec):
        ra, dec = math.radians(ra), math.radians(dec)
        return [math.cos(dec) * math.cos(ra), math.cos(dec) * math.sin(ra), math.sin(dec)]

    def position(self, tic, star=None):
        if star and star.get('ra') is not None and star.get('dec') is not None:
            return star['ra'], star['dec']
        if str(tic) in self.positions:
            return self.positions[str(tic)]
        path = archive.root() / 'metadata' / 'stars' / f'{tic}.json'
        try:
            stat = path.stat()
            value = archive._read_cached_json(str(path), stat.st_mtime_ns, stat.st_size)['star']
            if value.get('ra') is not None and value.get('dec') is not None:
                return value['ra'], value['dec']
        except (OSError, ValueError, KeyError):
            pass
        return None

    def checked(self, tic, star=None):
        return self.data.get('complete') and (not self.sky or self.position(tic, star) is not None)

    def references(self, tic, star=None):
        rows = list(self.by_tic.get(str(tic), []))
        position = self.position(tic, star)
        if position and self.tree is not None:
            indices = self.tree.query_ball_point(self.vector(*position), 2 * math.sin(math.radians(2 / 3600) / 2))
            rows.extend(self.sky[index] for index in indices)
        return rows

    def period_association(self, tic, period):
        """A list without epochs cannot establish that a same-period signal is new."""
        if not period or period <= 0:
            return False
        return any(row.get('period') and any(abs(period / (row['period'] * ratio) - 1) < .01 for ratio in (.5, 1., 2.))
                   for row in self.references(tic))


def catalog_index(data):
    global _prepared
    with _lock:
        if _prepared is None or _prepared[0] is not data:
            _prepared = data, CatalogIndex(data)
        return _prepared[1]


@lru_cache(maxsize=2048)
def _saved_star(path, modified, size):
    star = json.loads(gzip.decompress(Path(path).read_bytes()))
    return {'star': star.get('star') or {}, 'groups': [{k: group.get(k) for k in
        ('id', 'best_period_days', 'members', 'known', 'duration_hours')} for group in star.get('groups', [])]}


def saved_star(tic, campaign):
    from .hunt import folder
    path = folder() / 'stars' / campaign / f'{tic}.json.gz'
    try:
        stat = path.stat()
        return _saved_star(str(path), stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        return {'star': {}, 'groups': []}


def assess(dip, index):
    saved = saved_star(dip['tic'], dip['campaign'])
    group = next((g for g in saved['groups'] if g['id'] == dip.get('group_id')), None)
    references = index.references(dip['tic'], saved['star'])
    mid, duration = dip['mid_btjd'] + 2457000, dip['duration_hours'] / 24
    period = dip.get('period_days')
    times = [value + 2457000 for value in (group.get('members') or [])] if group else [mid]
    matches, uncertain = [], []
    for row in references:
        if period:
            match = evaluate_ephemeris_match({'period_days': period, 'epoch_bjd_tdb': mid,
                'duration_days': duration}, row, observed_times=times)
        else:
            epoch, known_period = row.get('epoch'), row.get('period')
            offset = abs((mid - epoch + known_period / 2) % known_period - known_period / 2) if epoch is not None and known_period else None
            width = (duration + (row.get('duration_hours') or dip['duration_hours']) / 24) / 2
            match = {**row, 'match_confidence': 'single_event_association'} if offset is not None and offset <= width else None
        if not match or match['match_confidence'] == 'inconsistent_ephemeris':
            continue
        (uncertain if match['match_confidence'] == 'period_only' else matches).append({k: match.get(k) for k in ('source', 'name', 'disposition', 'match_confidence')})
    flags = KNOWN_FLAGS & set(dip.get('flags', []))
    if matches or flags or (group and group.get('known')):
        return {'status': 'known', 'matches': matches, 'reason': 'Previously reported signal'}
    if uncertain or not index.checked(dip['tic'], saved['star']):
        return {'status': 'incomplete', 'matches': uncertain, 'reason': 'Catalog checks incomplete'}
    return {'status': 'unmatched', 'matches': [], 'reason': 'No match in checked catalogs'}


def unavailable(index):
    """Expose failed required checks separately from work that is still running."""
    return sorted({check['source'] for check in index.data.get('checks', [])
                   if not check.get('optional') and check.get('status') != 'checked'})
