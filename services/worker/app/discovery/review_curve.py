"""Folded TESS light curves for reviewing Second look and survey signals.

The fold uses SPOC's published period, epoch and duration, or the survey's own
measured ones, unchanged; nothing is fitted. Flux is the archive's corrected flux
read by ``load_curve`` and detrended with the transit windows masked, then
measured by the survey's ``vet_signal``. Builds run in the background because downloads can outlast the
web proxy's request timeout; the client polls.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import second_look
from .archive import ArchiveError, atomic_json

VERSION = 'second-look-curve-3'  # 3 adds catalogued variable stars
SECTORS = 6
POINTS = 2500
TIMELINE_POINTS = 3000
RETRY_SECONDS = 600
PENDING = 8
# Curves are a rebuildable cache (about 120 KB each); the oldest are removed past this count.
KEEP = 2000
log = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='second-look-curve')
_lock = threading.Lock()
_pending: set[str] = set()


def _path(identifier):
    return second_look.folder() / 'curves' / f'{identifier}.json'


def _saved(identifier):
    try:
        saved = json.loads(_path(identifier).read_text())
    except (OSError, ValueError):
        return None
    return saved if isinstance(saved, dict) and saved.get('version') == VERSION else None


def get(owner, identifier):
    """A ready or failed curve, else start building it and report progress."""
    item, _ = second_look.get(owner, identifier)
    return _cached(item)


def survey(manager, owner, job_id, rank):
    """The same review panels for one of the survey's own signals, at its measured ephemeris."""
    from .compression import result_documents
    job = manager.read(owner, job_id)
    directory = manager.directory(owner, job['id'], restore=False)
    for _, result in result_documents(directory):
        for candidate in result.get('candidates', []):
            if candidate.get('rank') == rank:
                return _cached({'id': f"survey-{job['id']}-{rank}", 'tic': str(result['tic']), 'period_days': candidate.get('period_days'),
                                'epoch_btjd': candidate.get('epoch_btjd'), 'duration_hours': candidate.get('duration_hours')})
    raise FileNotFoundError('Signal not found.')


def _cached(item):
    saved = _saved(item['id'])
    if saved and (saved['state'] == 'ready' or time.time() - saved.get('built_at', 0) < RETRY_SECONDS):
        from .hunt import catalogued_binary
        return {**saved, 'binary_catalog': catalogued_binary(item.get('tic'), item.get('period_days'))}
    with _lock:
        if item['id'] not in _pending:
            if len(_pending) >= PENDING:
                return {'state': 'queued'}
            _pending.add(item['id'])
            _pool.submit(_build, item)
    return {'state': 'building'}


class _Unsaved:
    """Review curves keep the catalogue answer, not the archive responses investigations retain."""
    def save(self, *args, **kwargs):
        pass


def variables(item):
    """Catalogued variable stars within 2.5′, from the investigations' archive checks.

    A catalogue outage reports itself; it never fails the light curve."""
    from .archive_checks import known_variables
    try:
        position = second_look.positions([item['tic']]).get(item['tic'])
        if not position or not item.get('period_days'):
            return {'status': 'unavailable', 'variables': [], 'failures': [{'catalog': 'all', 'error': 'No TIC position or period.'}]}
        return known_variables({'ra': position[0], 'dec': position[1]}, item['period_days'], _Unsaved())
    except (ArchiveError, OSError, ValueError) as exc:
        return {'status': 'unavailable', 'variables': [], 'failures': [{'catalog': 'all', 'error': str(exc)}]}


def _build(item):
    try:
        try:
            result = {'state': 'ready', **measure(item)}
        except (ArchiveError, ValueError, OSError) as exc:
            result = {'state': 'failed', 'error': str(exc)}
        except Exception:  # A background failure must still reach the reviewer.
            log.exception('Second look curve failed for %s', item['id'])
            result = {'state': 'failed', 'error': 'The light curve could not be built. Retry later.'}
        result['variables'] = variables(item)
        path = _path(item['id'])
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, {**result, 'version': VERSION, 'signal': item['id'], 'built_at': time.time()})
        _trim(path.parent)
    finally:
        # Released only after the result is saved, so a poll in between cannot start a second build.
        with _lock:
            _pending.discard(item['id'])


def _trim(folder):
    saved = []
    for entry in folder.glob('*.json'):
        try:
            saved.append((entry.stat().st_mtime, entry))
        except FileNotFoundError:
            continue
    for _, entry in sorted(saved)[:max(0, len(saved) - KEEP)]:
        entry.unlink(missing_ok=True)


def _round(rows, digits):
    return [[round(float(value), digit) for value, digit in zip(row, digits)] for row in rows]


def _stride(mask, limit):
    """Evenly spaced indices, so a dense fold stays drawable without sampling noise."""
    indices = np.flatnonzero(mask)
    return indices if len(indices) <= limit else indices[np.linspace(0, len(indices) - 1, limit).astype(int)]


def choose(products, period, epoch, duration, recent):
    """Sectors with a predicted transit first, most recent first, then other recent sectors.

    Long-period signals transit in few sectors; the most recent sectors alone
    can miss every event. MAST times are MJD; BTJD = MJD - 56999.5 to within the
    barycentric correction, which the duration margin covers.
    """
    def transits(product):
        try:
            start, end = float(product['t_min']) - 56999.5, float(product['t_max']) - 56999.5
        except (KeyError, TypeError, ValueError):
            return False
        return epoch + math.ceil((start - duration - epoch) / period) * period <= end + duration
    covered = [product for product in products if transits(product)]
    chosen = recent(covered, SECTORS) if covered else []
    others = [product for product in products if product not in chosen]
    if len(chosen) < SECTORS and others:
        chosen += recent(others, SECTORS - len(chosen))
    return sorted(chosen, key=lambda product: int(product['sequence_number']))


def red_noise(times, flux, sectors, keep, width):
    """Time-averaging factor β (Pont et al. 2006) at the transit duration; 1 for white noise.

    Out-of-transit residuals are binned to the duration within each sector. β is
    the binned scatter over its white-noise expectation, never below 1. Robust
    scatter keeps flares and residual eclipses from dominating.
    """
    from .science import bin_series
    robust = lambda values: 1.4826 * float(np.median(np.abs(values - np.median(values))))
    ratios, weights = [], []
    for sector in np.unique(sectors[keep]):
        use = keep & (sectors == sector)
        if use.sum() < 50:
            continue
        cadence = float(np.median(np.diff(times[use])))
        per_bin = width / cadence if cadence > 0 else 0
        if per_bin < 2:
            continue
        _, binned, _ = bin_series(times[use], flux[use], np.ones(use.sum()), width)
        if len(binned) < 8:
            continue
        expected = robust(flux[use]) / math.sqrt(per_bin) * math.sqrt(len(binned) / (len(binned) - 1))
        if expected > 0:
            ratios.append(robust(binned) / expected)
            weights.append(len(binned))
    return max(1., float(np.average(ratios, weights=weights))) if ratios else 1.


def measure(item, products=None):
    from .archive import host_products, prefetch_products, recent_products
    from .science import binned_fold, bin_series, detrend, load_curve, phase, vet_signal
    period, epoch = item.get('period_days'), item.get('epoch_btjd')
    if not period or epoch is None:
        raise ValueError('SPOC lists no period or epoch for this signal.')
    hours = item.get('duration_hours')
    assumed = not (hours and 0 < hours < 24 * period)
    duration = min(period * .05, .25) if assumed else hours / 24
    available = host_products(item['tic']) if products is None else products
    products = choose(available, period, epoch, duration, recent_products)
    if not products:
        raise ArchiveError('No public TESS light curve for this star.')
    curves, skipped = [], []
    for path, product in zip(prefetch_products(products), products):
        try:
            curves.append(load_curve(path, product, item['tic']))
        except ArchiveError as exc:
            skipped.append({'sector': int(product['sequence_number']), 'reason': str(exc)})
    if not curves:
        raise ArchiveError('No usable TESS light curve for this star.')
    times = np.concatenate([c['time'] for c in curves])
    order = np.argsort(times)
    times, flux, error, sectors = (np.concatenate([c[key] for c in curves])[order] for key in ('time', 'flux', 'error', 'sector'))
    window = min(5., max(2., 6 * duration))
    trend = detrend(times, flux, sectors, window, np.abs(phase(times, period, epoch)) < duration)
    flux, error = flux / trend, error / trend
    vet = vet_signal(times, flux, error, sectors, period, epoch, duration, {'signals': [], 'checks': []})
    ph = phase(times, period, epoch)
    outside = (np.abs(ph) > duration) & (np.abs(phase(times, period, epoch + period / 2)) > duration)
    beta = red_noise(times, flux, sectors, outside, duration)
    scaled = {key: vet[key] / beta if vet[key] is not None else None for key in ('snr', 'odd_even_sigma', 'secondary_sigma')}
    half = min(period / 2, duration * 3)
    near = np.abs(ph) < half
    cycles = np.round((times - epoch) / period).astype(int)
    odd, even = cycles % 2 == 1, cycles % 2 == 0
    picked = _stride(near, POINTS)
    width = max(30 / 1440, float(sum(np.ptp(times[sectors == s]) for s in np.unique(sectors))) / TIMELINE_POINTS)
    timeline = []
    for sector in np.unique(sectors):
        use = sectors == sector
        t, f, _ = bin_series(times[use], flux[use], error[use], width)
        start, end = times[use].min() - duration / 2, times[use].max() + duration / 2
        first, last = int(np.ceil((start - epoch) / period)), int(np.floor((end - epoch) / period))
        # Only predicted transits with measurements are marked; gaps stay unmarked.
        marks = [epoch + n * period for n in range(first, last + 1)
                 if np.any(np.abs(times[use] - (epoch + n * period)) < duration / 2)][:200]
        timeline.append({'sector': int(sector), 'points': _round(zip(t, f), (4, 6)), 'transits': [round(float(m), 4) for m in marks]})
    return {
        'ephemeris': {'period_days': period, 'epoch_btjd': epoch, 'duration_hours': duration * 24, 'duration_assumed': assumed},
        'sectors': [{'sector': c['metadata']['sector'], 'pipeline': c['metadata']['pipeline'],
                     'cadence_seconds': c['metadata']['cadence_seconds']} for c in curves],
        'skipped': skipped, 'detrend_days': window,
        # Significances are divided by β; depth errors stay the formal ones for comparison.
        'measured': {**{key: vet[key] for key in ('depth_ppm', 'depth_error_ppm', 'transits')}, **scaled, 'red_noise': beta},
        'events': [{key: event[key] for key in ('epoch', 'depth_ppm', 'error_ppm')} for event in vet['events'][:200]],
        'transit': {'points': _round(zip(ph[picked] * 24, flux[picked]), (3, 6)), 'bins': _round(vet['folded'], (3, 6, 6, 0))},
        'odd': _round(binned_fold(times[odd], flux[odd], error[odd], period, epoch, duration), (3, 6, 6, 0)),
        'even': _round(binned_fold(times[even], flux[even], error[even], period, epoch, duration), (3, 6, 6, 0)),
        'secondary': _round(binned_fold(times, flux, error, period, epoch + period / 2, duration), (3, 6, 6, 0)),
        'timeline': timeline,
    }
