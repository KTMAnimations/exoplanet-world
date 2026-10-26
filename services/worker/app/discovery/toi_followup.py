"""Follow-up targets from NASA's TOI table: lost timing and two-transit periods.

Read-only. Predictions propagate the catalog epoch and period with their
published errors and zero covariance, σ² = σ_T0² + n²σ_P². Ground-based timings
posted on ExoFOP are not in the archive table, so some listed ephemerides may
already be refreshed elsewhere. Nothing here is a disposition.

ExoFOP's TOI table adds each TOI's count of ground-based time-series uploads, so
observers can prefer TOIs nobody has followed; those uploads' timings are not used.
The counts refresh in the background because ExoFOP's export can be slow.

A transit time is lost once its 1σ uncertainty exceeds half the transit
duration (Zellem et al. 2020). A listed period above 300 days is usually the
gap between two TESS transits; the true period is then the gap divided by a
whole number, and TESS data without a transit rule periods out.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .archive import ArchiveError, atomic_json, cached_json, request_bytes, root

VERSION = 'followup-1'
URL = 'https://exoplanetarchive.ipac.caltech.edu/TAP/sync'
EXOFOP = 'https://exofop.ipac.caltech.edu/tess/download_toi.php'
QUERY = ('select toi,tid,tfopwg_disp,pl_tranmid,pl_tranmiderr1,pl_tranmiderr2,pl_orbper,pl_orbpererr1,pl_orbpererr2,'
         "pl_trandurh,pl_trandep,st_tmag,st_rad,st_logg,pl_rade,ra,dec,rowupdate from toi where tfopwg_disp in ('PC','APC')")
GAP_DAYS = 300
PAGE_SIZE = 50
# Rough reach from the candidate-finding report: 6-inch telescopes need about 1%
# at Tmag ≤ 12, 0.35–0.4 m telescopes about 0.3% at Tmag ≤ 13. Not measured here.
TIERS = {'6in': (10_000, 12.), '40cm': (3_000, 13.)}
MAX_SECTORS = 30
MAX_ALIASES = 1000
COVERED = .6
log = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='followup-periods')
_lock = threading.Lock()
_pending: set[str] = set()
_ground_failed = 0.
_ground_thread: threading.Thread | None = None


def _number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _error(*values):
    """The larger published error magnitude; a missing or zero error stays unknown."""
    known = [abs(v) for v in map(_number, values) if v is not None and v != 0]
    return max(known) if known else None


def parse(content: bytes):
    rows = []
    for row in csv.DictReader(io.StringIO(content.decode('utf-8-sig'))):
        rows.append({'toi': row['toi'], 'tic': str(int(float(row['tid']))) if _number(row['tid']) else None,
                     'disposition': row['tfopwg_disp'], 'epoch_bjd': _number(row['pl_tranmid']),
                     'epoch_error_days': _error(row['pl_tranmiderr1'], row['pl_tranmiderr2']),
                     'period_days': _number(row['pl_orbper']), 'period_error_days': _error(row['pl_orbpererr1'], row['pl_orbpererr2']),
                     'duration_hours': _number(row['pl_trandurh']), 'depth_ppm': _number(row['pl_trandep']),
                     'tmag': _number(row['st_tmag']), 'star_radius': _number(row['st_rad']), 'star_logg': _number(row['st_logg']),
                     'radius_earth': _number(row['pl_rade']), 'ra': _number(row['ra']), 'dec': _number(row['dec']),
                     'updated': row['rowupdate'] or None})
    if not rows:
        raise ArchiveError('The TOI table was empty. Retry later.')
    return rows


def ground_counts(content: bytes):
    counts = {}
    for row in csv.DictReader(io.StringIO(content.decode('utf-8-sig'))):
        value = _number(row.get('Time Series Observations'))
        if row.get('TOI') and value is not None:
            counts[row['TOI']] = int(value)
    return counts


def ground():
    """Saved ExoFOP counts; a missing or day-old copy refreshes in the background.

    The ExoFOP export can take over a minute, longer than the web proxy waits, so
    a listing never blocks on it: counts are unknown until the first refresh lands.
    """
    global _ground_thread
    path = root() / 'toi-followup' / 'exofop-counts.json'
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        saved = {}
    stale = time.time() - saved.get('checked_at', 0) > 86400
    with _lock:
        running = _ground_thread is not None and _ground_thread.is_alive()
        if stale and not running and time.time() - _ground_failed > 3600:
            _ground_thread = threading.Thread(target=_refresh_ground, args=(path,), name='followup-exofop', daemon=True)
            _ground_thread.start()
    return saved.get('counts', {})


def _refresh_ground(path):
    global _ground_failed
    try:
        counts = ground_counts(request_bytes(EXOFOP, params={'sort': 'toi', 'output': 'csv'}, max_bytes=32 * 1024**2, timeout=180))
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, {'checked_at': time.time(), 'source': EXOFOP, 'counts': counts})
    except (ArchiveError, OSError):
        _ground_failed = time.time()


def catalog():
    def fetch():
        content = request_bytes(URL, params={'query': QUERY, 'format': 'csv'}, max_bytes=32 * 1024**2, timeout=120)
        return {'checked_at': time.time(), 'rows': parse(content)}
    return {**cached_json('followup-toi:' + QUERY, 86400, fetch), 'ground': ground()}


def now_bjd():
    from astropy.time import Time
    return float(Time.now().tdb.jd)


def utc(bjd, ra, dec):
    """BJD_TDB to UTC at the geocentre, removing the barycentric light travel time."""
    from astropy import units as u
    from astropy.coordinates import EarthLocation, SkyCoord
    from astropy.time import Time
    bjd = np.atleast_1d(np.asarray(bjd, dtype=float))
    if ra is None or dec is None:
        return [None] * len(bjd)
    moment = Time(bjd, format='jd', scale='tdb', location=EarthLocation.from_geocentric(0, 0, 0, unit=u.m))
    travel = moment.light_travel_time(SkyCoord(ra, dec, unit='deg'), kind='barycentric')
    return [value[:16] + 'Z' for value in (moment - travel).utc.isot]


def tier(row, name):
    if name == 'all':
        return True
    depth, magnitude = TIERS[name]
    return row['depth_ppm'] is not None and row['depth_ppm'] >= depth and row['tmag'] is not None and row['tmag'] <= magnitude


def timing(row, moment):
    """The next predicted transits and their 1σ uncertainties, in days."""
    period, epoch = row['period_days'], row['epoch_bjd']
    first = math.ceil((moment - epoch) / period)
    cycles = np.arange(first, first + 3)
    sigma = np.hypot(row['epoch_error_days'], cycles * row['period_error_days'])
    return epoch + cycles * period, sigma


def lost(rows, moment):
    found = []
    for row in rows:
        if not (row['period_days'] and 0 < row['period_days'] <= GAP_DAYS and row['epoch_bjd'] and row['duration_hours']
                and row['epoch_error_days'] is not None and row['period_error_days'] is not None):
            continue
        mids, sigma = timing(row, moment)
        if sigma[0] > row['duration_hours'] / 48:
            found.append((row, mids, sigma))
    # Shortest observing window first: the duration plus ±1σ must fit in a night.
    found.sort(key=lambda entry: (entry[0]['duration_hours'] / 24 + 2 * entry[2][0], entry[0]['toi']))
    return found


def gaps(rows):
    found = [row for row in rows if row['period_days'] and row['period_days'] > GAP_DAYS and row['epoch_bjd'] and row['duration_hours']]
    return sorted(found, key=lambda row: (-(row['depth_ppm'] or 0), row['toi']))


def public(row, mids=None, sigma=None, ground=None):
    item = {key: row[key] for key in ('toi', 'tic', 'disposition', 'period_days', 'duration_hours', 'depth_ppm', 'tmag', 'radius_earth', 'updated')}
    item['ground_series'] = (ground or {}).get(row['toi'])
    item['links'] = {'exofop': f'https://exofop.ipac.caltech.edu/tess/target.php?id={row["tic"]}'}
    if mids is not None:
        times = utc(mids, row['ra'], row['dec'])
        item['timing_sigma_hours'] = float(sigma[0] * 24)
        item['window_hours'] = float(row['duration_hours'] + 2 * sigma[0] * 24)
        item['next'] = [{'mid_bjd_tdb': float(mid), 'mid_utc': when, 'sigma_hours': float(s * 24)} for mid, when, s in zip(mids, times, sigma)]
    return item


def listing(view='lost', reach='40cm', number=1, moment=None, unobserved=False):
    if view not in {'lost', 'gaps'}:
        raise ValueError('Unknown view.')
    if reach not in {*TIERS, 'all'}:
        raise ValueError('Unknown telescope.')
    data = catalog()
    moment = now_bjd() if moment is None else moment
    entries = lost(data['rows'], moment) if view == 'lost' else [(row, None, None) for row in gaps(data['rows'])]
    ground = data.get('ground') or {}
    selected = [entry for entry in entries if tier(entry[0], reach) and (not unobserved or ground.get(entry[0]['toi']) == 0)]
    start = (number - 1) * PAGE_SIZE
    counts = {'lost': len(lost(data['rows'], moment)), 'gaps': len(gaps(data['rows']))}
    return {'items': [public(*entry, ground=ground) for entry in selected[start:start + PAGE_SIZE]], 'page': number,
            'has_more': len(selected) > start + PAGE_SIZE, 'matching': len(selected), 'counts': counts,
            'checked_at': data['checked_at'], 'source': {'url': URL, 'query': QUERY, 'ground': EXOFOP if ground else None}, 'tiers': TIERS}


# Two-transit periods -------------------------------------------------------

def _path(toi):
    return root() / 'toi-followup' / 'periods' / f'{toi}.json'


def periods(toi):
    """Saved alias check, else start one; the client polls like review curves."""
    row = next((r for r in catalog()['rows'] if r['toi'] == toi), None)
    if row is None or row not in gaps(catalog()['rows']):
        raise FileNotFoundError(toi)
    try:
        saved = json.loads(_path(toi).read_text())
        if saved.get('version') == VERSION and (saved['state'] == 'ready' or time.time() - saved['built_at'] < 600):
            return saved
    except (OSError, ValueError, KeyError):
        pass
    with _lock:
        if toi not in _pending:
            _pending.add(toi)
            _pool.submit(_build, row)
    return {'state': 'building'}


def _build(row):
    try:
        try:
            result = {'state': 'ready', **check(row)}
        except (ArchiveError, ValueError, OSError) as exc:
            result = {'state': 'failed', 'error': str(exc)}
        except Exception:
            log.exception('Period check failed for TOI %s', row['toi'])
            result = {'state': 'failed', 'error': 'The period check could not run. Retry later.'}
        path = _path(row['toi'])
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, {**result, 'version': VERSION, 'toi': row['toi'], 'built_at': time.time()})
    finally:
        # Released only after the result is saved, so a poll in between cannot start a second check.
        with _lock:
            _pending.discard(row['toi'])


def circular_duration(period, radius, logg, depth_ppm):
    """Central-transit duration in hours for a circular orbit, from the star's density."""
    if not (radius and logg and period):
        return None
    gravity, metres = 10 ** logg / 100, radius * 6.957e8
    scaled = (gravity * (period * 86400) ** 2 / (4 * math.pi ** 2 * metres)) ** (1 / 3)
    ratio = math.sqrt(max(depth_ppm or 0, 0) / 1e6)
    if scaled <= 1 + ratio:
        return None
    return period * 24 / math.pi * math.asin((1 + ratio) / scaled)


def _depth(times, flux, error, mid, half):
    """Mean in-transit deficit and its error, against a local baseline; None when the window is not covered."""
    start, end = np.searchsorted(times, [mid - half, mid + half])
    inside = slice(start, end)
    cadence = np.median(np.diff(times)) if len(times) > 1 else 0
    if cadence <= 0 or (end - start) * cadence < COVERED * 2 * half:
        return None
    lo, hi = np.searchsorted(times, [mid - 4 * half, mid + 4 * half])
    around = np.r_[lo:start, end:hi]
    around = around[np.abs(times[around] - mid) > 2 * half]
    if len(around) < 10:
        return None
    w_in, w_out = 1 / error[inside] ** 2, 1 / error[around] ** 2
    deficit = np.average(flux[around], weights=w_out) - np.average(flux[inside], weights=w_in)
    scatter = np.std(flux[around]) / math.sqrt(max(1, end - start))  # red noise floor
    return float(deficit), float(max(math.sqrt(1 / w_in.sum() + 1 / w_out.sum()), scatter))


def check(row, products=None):
    """Rule out gap/n periods with TESS light curves that show no transit."""
    from .archive import host_products, prefetch_products, recent_products
    from .science import detrend, load_curve
    gap, epoch = row['period_days'], row['epoch_bjd'] - 2457000
    duration, depth = row['duration_hours'] / 24, (row['depth_ppm'] or 0) / 1e6
    if depth <= 0:
        raise ValueError('The catalog lists no transit depth for this TOI.')
    available = host_products(row['tic']) if products is None else products
    chosen = recent_products(available, MAX_SECTORS) if available else []
    if not chosen:
        raise ArchiveError('No public TESS light curve for this star.')
    curves = []
    for path, product in zip(prefetch_products(chosen), chosen):
        try:
            curves.append(load_curve(path, product, row['tic']))
        except ArchiveError:
            continue
    if not curves:
        raise ArchiveError('No usable TESS light curve for this star.')
    times = np.concatenate([c['time'] for c in curves])
    order = np.argsort(times)
    times, flux, error, sectors = (np.concatenate([c[k] for c in curves])[order] for k in ('time', 'flux', 'error', 'sector'))
    known = epoch + gap * np.round((times - epoch) / gap)
    trend = detrend(times, flux, sectors, max(2., 6 * duration), np.abs(times - known) < duration)
    flux, error = flux / trend, error / trend
    half = duration / 4  # central half of the transit, robust to timing and ingress shape
    seen = []
    for k in range(int(np.floor((times.min() - epoch) / gap)), int(np.ceil((times.max() - epoch) / gap)) + 1):
        measured = _depth(times, flux, error, epoch + k * gap, half)
        if measured:
            seen.append({'mid_btjd': epoch + k * gap, 'depth_ppm': measured[0] * 1e6, 'error_ppm': measured[1] * 1e6})
    moment = now_bjd() - 2457000
    results, excluded = [], 0
    smallest, shortest = max(1., 2 * duration), gap
    for n in range(1, MAX_ALIASES + 1):
        period = gap / n
        if period < smallest:
            break
        shortest = period
        ruled, supported = None, 0
        cycles = np.arange(math.floor((times.min() - epoch) / period), math.ceil((times.max() - epoch) / period) + 1)
        for cycle in cycles:
            if cycle % n == 0:
                continue  # the catalog's own transits
            measured = _depth(times, flux, error, epoch + cycle * period, half)
            if not measured:
                continue
            deficit, uncertainty = measured
            if deficit + 3 * uncertainty < depth / 2:
                ruled = float(epoch + cycle * period)
                break
            if deficit - 3 * uncertainty > depth / 2:
                supported += 1
        if ruled is not None:
            excluded += 1
            continue
        expected = circular_duration(period, row['star_radius'], row['star_logg'], row['depth_ppm'])
        first = math.ceil((moment - epoch) / period)
        cycles = np.arange(first, first + 2)
        sigma = np.hypot(row['epoch_error_days'] or 0, cycles * (row['period_error_days'] or 0) / n)
        mids = epoch + cycles * period + 2457000
        results.append({'n': n, 'period_days': period, 'transits_seen': supported,
                        'duration_ratio': row['duration_hours'] / expected if expected else None,
                        'next': [{'mid_bjd_tdb': float(m), 'mid_utc': u, 'sigma_hours': float(s * 24)}
                                 for m, u, s in zip(mids, utc(mids, row['ra'], row['dec']), sigma)]})
    return {'sectors': sorted({c['metadata']['sector'] for c in curves}), 'catalog_transits': seen,
            'excluded': excluded, 'remaining': results, 'shortest_checked_days': shortest,
            'truncated': gap / (MAX_ALIASES + 1) >= smallest}
