"""Transit hunt: single dips, dip pairs and dip trains in stitched TESS light curves.

Pipelines look for repeating transits inside short windows. Long-period planets
show one or two dips years apart, and planets around eclipsing binaries transit
at irregular times. The hunt stitches up to 30 sectors per star, removes what is
already known (catalogued planet transits, or both eclipses of a catalogued
binary and its out-of-eclipse variation), and searches the rest for individual
box-shaped dips.

Nothing is fitted to a planet model and nothing here is a disposition: dips go
to people for review. Thresholds and their measured recovery and false-alarm
rates are in docs/hunt.md.
"""
from __future__ import annotations

import collections
import gzip
import json
import logging
import math
import os
import sqlite3
import threading
import time
from uuid import NAMESPACE_URL, uuid5

import numpy as np

VERSION = 'hunt-4'
# Earlier versions whose dip detection is identical (hunt-4 changed only vetting and
# grouping): their stars without dips are already searched, and stars with dips are
# searched again before anything else so the review list refills first.
SAME_SEARCH = ('hunt-3',)
BIN_DAYS = 10 / 1440
DURATIONS_HOURS = (2., 3., 4.5, 6.5, 9., 13., 19.)
# Each duration group is detrended with a running median about four times its
# longest dip: one dip cannot pull the median down, and slower variability that
# would otherwise act as red noise is removed.
GROUPS = ((.75, (2., 3., 4.5)), (1.5, (6.5, 9.)), (3., (13., 19.)))
DETREND_DAYS = 3.
SEGMENT_GAP_DAYS = .5
THRESHOLD = 7.
GUARD = .25  # fraction of the duration kept empty between the dip and its baseline
COVERAGE = .75
MAX_EVENTS = 12
MAX_PERIODS = 1000
WIDE = .4  # baselines this fraction of the depth below the flux further out: part of a wider dimming (injections at SNR ≥ 10 reach 0.35)


def robust_std(values):
    values = values[np.isfinite(values)]
    if len(values) < 5:
        return np.nan
    return 1.4826 * float(np.median(np.abs(values - np.median(values))))


def segments(times, sectors):
    """Contiguous runs: a new segment starts at each sector change or gap over half a day."""
    if not len(times):
        return np.zeros(0, dtype=int)
    breaks = np.r_[False, (np.diff(times) > SEGMENT_GAP_DAYS) | (np.diff(sectors) != 0)]
    return np.cumsum(breaks)


def bin_curve(times, flux, raw, sectors, width=BIN_DAYS):
    """Mean flux on a fixed grid per sector, with the cadence count per bin."""
    out = {key: [] for key in ('time', 'flux', 'raw', 'sector', 'count', 'step')}
    for sector in np.unique(sectors):
        use = sectors == sector
        t, f, r = times[use], flux[use], raw[use]
        index = np.floor((t - t[0]) / width).astype(int)
        keys, inverse, counts = np.unique(index, return_inverse=True, return_counts=True)
        out['time'].append(np.bincount(inverse, t) / counts)
        out['flux'].append(np.bincount(inverse, f) / counts)
        out['raw'].append(np.bincount(inverse, r) / counts)
        out['sector'].append(np.full(len(keys), sector))
        out['count'].append(counts)
        cadence = float(np.median(np.diff(t))) if len(t) > 1 else width
        out['step'].append(np.full(len(keys), max(width, cadence)))
    return {key: np.concatenate(value) if value else np.zeros(0) for key, value in out.items()}


def known_windows(times, signals):
    """Points inside catalogued transits or eclipses; each signal gives (epoch, period, half-width) windows."""
    inside = np.zeros(len(times), dtype=bool)
    for signal in signals:
        if not signal.get('mask', True):
            continue
        period, half = signal['period_days'], signal['half_width_days']
        for epoch in signal['epochs_btjd']:
            if period and period > 0:
                offset = (times - epoch + period / 2) % period - period / 2
            else:
                offset = times - epoch
            inside |= np.abs(offset) < half
    return inside


def remove_phase_model(times, flux, period, keep, bins=200):
    """Divide out a binary's median out-of-eclipse shape folded at its period.

    Ellipsoidal and reflection variation repeats at the binary period and would
    otherwise leave dips after a running median. Only unmasked points shape the model.
    """
    phase = ((times / period) % 1.)
    index = np.minimum((phase * bins).astype(int), bins - 1)
    model = np.full(bins, np.nan)
    for b in range(bins):
        values = flux[keep & (index == b)]
        if len(values) >= 5:
            model[b] = np.median(values)
    good = np.isfinite(model)
    if good.sum() < bins // 4:
        return flux
    centers = (np.arange(bins) + .5) / bins
    # Periodic interpolation across empty (eclipse) bins.
    xs = np.r_[centers[good] - 1, centers[good], centers[good] + 1]
    ys = np.r_[model[good], model[good], model[good]]
    return flux / np.interp(phase, xs, ys)


def flatten(times, flux, segment, keep, window=DETREND_DAYS):
    """Running median of the unmasked points within each segment, interpolated to every point."""
    from scipy.ndimage import median_filter
    trend = np.full(len(flux), np.nan)
    for value in np.unique(segment):
        use = segment == value
        good = use & keep & np.isfinite(flux)
        if good.sum() < 10:
            continue
        t, f = times[good], flux[good]
        size = max(3, int(window / max(np.median(np.diff(t)), 1e-4)) | 1)
        smooth = median_filter(f, size=min(size, len(f) // 2 * 2 - 1 if len(f) > 2 else 1), mode='nearest')
        trend[use] = np.interp(times[use], t, smooth)
    return trend


def noise(residual, segment, keep, durations=DURATIONS_HOURS, step=None):
    """Per-segment white scatter and its red-noise factor β at each duration (Pont et al. 2006)."""
    sigma, beta = {}, {}
    for value in np.unique(segment):
        use = (segment == value) & keep & np.isfinite(residual)
        r = residual[use]
        s = robust_std(r)
        sigma[value] = s
        spacing = float(np.median(step[use])) if step is not None and use.any() else BIN_DAYS
        for hours in durations:
            n = max(1, int(round(hours / 24 / spacing)))
            chunks = len(r) // n
            if chunks < 6 or not np.isfinite(s) or s <= 0:
                beta[value, hours] = 1.5  # too little data to measure: assume moderate red noise
                continue
            means = r[:chunks * n].reshape(chunks, n).mean(axis=1)
            expected = s / math.sqrt(n) * math.sqrt(chunks / (chunks - 1))
            beta[value, hours] = max(1., robust_std(means) / expected) if expected > 0 else 1.5
    return sigma, beta


def box_at(times, residual, segment, sigma, beta, hours, mids, owner=None, step=None):
    """Box depth, uncertainty and coverage at arbitrary centre times.

    The baseline is the same width each side, separated from the box by a guard
    of a quarter duration. A box counts as covered only with 75% of its cadences
    and half of each baseline side present.
    """
    duration = hours / 24
    half, guard = duration / 2, duration * GUARD
    base = max(duration, .25)
    cs = np.r_[0., np.cumsum(residual)]
    lo, hi = np.searchsorted(times, mids - half), np.searchsorted(times, mids + half, side='right')
    llo, lhi = np.searchsorted(times, mids - half - guard - base), np.searchsorted(times, mids - half - guard)
    rlo, rhi = np.searchsorted(times, mids + half + guard, side='right'), np.searchsorted(times, mids + half + guard + base, side='right')
    n_in, n_left, n_right = hi - lo, lhi - llo, rhi - rlo
    if owner is None:
        owner = np.clip(np.searchsorted(times, mids), 0, len(times) - 1)
    spacing = step[owner] if step is not None else BIN_DAYS  # 30-minute sectors have a third as many points
    expected_in, expected_side = duration / spacing, base / spacing
    both = (n_left >= .5 * expected_side) & (n_right >= .5 * expected_side)
    # A dip at a gap or sector edge keeps a full baseline on one side; vetting flags it.
    one = np.maximum(n_left, n_right) >= .9 * expected_side
    covered = (n_in >= COVERAGE * expected_in) & (both | one)
    segs = segment[owner]
    with np.errstate(invalid='ignore', divide='ignore'):
        inside = (cs[hi] - cs[lo]) / n_in
        left, right = (cs[lhi] - cs[llo]) / n_left, (cs[rhi] - cs[rlo]) / n_right
        baseline = (cs[lhi] - cs[llo] + cs[rhi] - cs[rlo]) / (n_left + n_right)
        s = np.array([sigma.get(v, np.nan) for v in segs]) * np.array([beta.get((v, hours), 1.5) for v in segs])
        error = s * np.sqrt(1 / n_in + 1 / (n_left + n_right))
        depth = baseline - inside
        snr = np.where(covered & (error > 0), depth / error, 0.)
    return {'depth': depth, 'error': error, 'snr': np.nan_to_num(snr), 'left': left, 'right': right,
            'n_in': n_in, 'lo': lo, 'hi': hi, 'covered': covered, 'both': both}


def box_scan(times, residual, segment, sigma, beta, hours, step=None):
    """A box centred on every bin."""
    return box_at(times, residual, segment, sigma, beta, hours, times, np.arange(len(times)), step)


def find_dips(times, residual, segment, sigma, beta, threshold=THRESHOLD, durations=DURATIONS_HOURS, step=None):
    """Strongest non-overlapping dips above the threshold across all durations."""
    from scipy.ndimage import maximum_filter1d
    candidates = []
    spacing = float(np.median(step)) if step is not None and len(step) else BIN_DAYS
    for hours in durations:
        scan = box_scan(times, residual, segment, sigma, beta, hours, step)
        width = max(3, int(hours / 24 / spacing) | 1)
        peaks = np.flatnonzero((scan['snr'] >= threshold) & (scan['snr'] == maximum_filter1d(scan['snr'], width)))
        for i in peaks:
            candidates.append({'index': int(i), 'mid_btjd': float(times[i]), 'duration_hours': hours,
                               'depth': float(scan['depth'][i]), 'error': float(scan['error'][i]), 'snr': float(scan['snr'][i]),
                               'left': float(scan['left'][i]), 'right': float(scan['right'][i]), 'both': bool(scan['both'][i]),
                               'lo': int(scan['lo'][i]), 'hi': int(scan['hi'][i])})
    candidates.sort(key=lambda c: -c['snr'])
    chosen = []
    for candidate in candidates:
        if all(abs(candidate['mid_btjd'] - other['mid_btjd']) > max(candidate['duration_hours'], other['duration_hours']) / 24
               for other in chosen):
            chosen.append(candidate)
    return chosen


def trough(dip, times, residual, segment, sigma, beta, step=None):
    """How far the baselines sit below the flux one baseline further out, as a fraction of the depth.

    After detrending, a transit's surroundings are flat. Variability the running
    median cannot follow leaves troughs whose cores look like dips; their
    baselines are still sloping down into the trough. Returns the mean drop over
    the sides with enough data in the dip's own segment, and its uncertainty,
    both divided by the depth; None when neither side can be measured.
    """
    duration = dip['duration_hours'] / 24
    edge = duration / 2 + duration * GUARD
    base = max(duration, .25)
    spacing = float(step[dip['index']]) if step is not None else BIN_DAYS
    own = segment == segment[dip['index']]
    s = sigma.get(segment[dip['index']], np.nan) * beta.get((segment[dip['index']], dip['duration_hours']), 1.5)
    drops, variances = [], []
    for sign in (-1, 1):
        near = own & (sign * (times - dip['mid_btjd']) > edge) & (sign * (times - dip['mid_btjd']) <= edge + base)
        outer = own & (sign * (times - dip['mid_btjd']) > edge + base) & (sign * (times - dip['mid_btjd']) <= edge + 2 * base)
        if near.sum() < .5 * base / spacing or outer.sum() < .5 * base / spacing:
            continue
        drops.append(float(residual[outer].mean() - residual[near].mean()))
        variances.append(s ** 2 * (1 / near.sum() + 1 / outer.sum()))
    if not drops or not np.isfinite(s) or dip['depth'] <= 0:
        return None
    return float(np.mean(drops)) / dip['depth'], math.sqrt(sum(variances)) / len(drops) / dip['depth']


def vet(dip, times, residual, raw_residual, segment, sigma, edges, beta=None, step=None):
    """Flags a reviewer would check first. A flag never deletes a dip."""
    flags = []
    depth, error = dip['depth'], dip['error']
    side_error = error * math.sqrt(2)
    if not dip.get('both', True):
        flags.append('one-sided')
    elif abs(dip['left'] - dip['right']) > max(.5 * depth, 3 * side_error):
        flags.append('step')
    measured = trough(dip, times, residual, segment, sigma, beta or {}, step)
    dip['trough'] = measured
    if measured and measured[0] > max(WIDE, 3 * measured[1]):
        flags.append('wide')
    inside = slice(dip['lo'], dip['hi'])
    t, r = times[inside], residual[inside]
    mid = dip['mid_btjd']
    first, second = r[t < mid], r[t >= mid]
    if len(first) > 2 and len(second) > 2:
        difference = abs(first.mean() - second.mean())
        if difference > max(.5 * depth, 3 * error * math.sqrt(2)):
            flags.append('asymmetric')
    s = sigma.get(segment[dip['index']], np.nan)
    if np.isfinite(s) and s > 0 and len(r) > 5 and robust_std(r - np.median(r)) > 2.5 * s:
        flags.append('noisy')
    # SAP keeps the photons PDC corrected; a dip absent there may be a correction artifact.
    raw_inside = raw_residual[inside]
    window = (times > mid - dip['duration_hours'] / 24 * 2) & (times < mid + dip['duration_hours'] / 24 * 2) & ~np.isin(np.arange(len(times)), np.arange(dip['lo'], dip['hi']))
    if len(raw_inside) and window.any():
        raw_depth = float(np.median(raw_residual[window]) - np.mean(raw_inside))
        dip['sap_ratio'] = raw_depth / depth if depth > 0 else None
        if depth > 0 and raw_depth < .3 * depth:
            flags.append('not-in-sap')
    distance = float(np.min(np.abs(edges - mid))) if len(edges) else np.inf
    if distance < dip['duration_hours'] / 24 + .5:
        flags.append('near-gap')
    dip['gap_distance_days'] = distance if np.isfinite(distance) else None
    return flags


def repeats(dip, times, product, segment, period):
    """Whether the dip recurs at the binary's period: an eclipse residual, not a circumbinary transit."""
    k = np.arange(math.floor((times[0] - dip['mid_btjd']) / period), math.ceil((times[-1] - dip['mid_btjd']) / period) + 1)
    k = k[k != 0]
    if not len(k):
        return False
    box = box_at(times, product['residual'], segment, product['sigma'], product['beta'], dip['duration_hours'], dip['mid_btjd'] + k * period,
                 step=product['step'])
    covered = box['covered']
    if covered.sum() < 2:
        return False
    return bool((covered & (box['depth'] > dip['depth'] / 2)).sum() >= .5 * covered.sum())


def near_eclipse(dip, signals):
    """Within twice a masked eclipse's half-width plus 0.1 d: eclipse timing drift, not a new transit."""
    for signal in signals:
        if signal['kind'] != 'eclipse' or not signal['period_days']:
            continue
        period = signal['period_days']
        offset = (dip['mid_btjd'] - signal['epochs_btjd'][0] + period / 2) % period - period / 2
        if abs(offset) < 2 * signal['half_width_days'] + .1:
            return True
    return False


def resembles(dip, signal):
    """Duration and, when catalogued, depth within a factor 2 of a catalogued planet's.

    The box grid steps by about 1.5 and the strongest box sits inside a limb-darkened
    transit, so a dip's duration is often a whole step below the catalogued one.
    """
    if not signal.get('duration_days') or not .5 <= dip['duration_hours'] / 24 / signal['duration_days'] <= 2:
        return False
    return not signal.get('depth_ppm') or .5 <= dip['depth'] * 1e6 / signal['depth_ppm'] <= 2


def known_transit(dip, signals):
    """A catalogued planet's transit left over after masking, for example from a lost ephemeris.

    The dip must also look like that planet (``resembles``). Timing alone would cover days.
    """
    for signal in signals:
        if signal['kind'] != 'transit' or not resembles(dip, signal):
            continue
        epoch, period = signal['epochs_btjd'][0], signal['period_days']
        offset = ((dip['mid_btjd'] - epoch + period / 2) % period - period / 2) if period else dip['mid_btjd'] - epoch
        if abs(offset) < signal['duration_days'] + 3 * signal['timing_sigma_days']:
            return True
    return False


def known_spacing(dips, signals):
    """Times of dips one or two catalogued periods (within 2%) from another dip that looks like that planet.

    These are a known planet's own transits when its catalogued ephemeris has
    drifted or its timing varies, so masking and ``known_transit`` missed them.
    """
    marked = set()
    usable = [d for d in dips if not SEVERE & set(d['flags'])]
    for signal in signals:
        period = signal.get('period_days')
        if signal['kind'] != 'transit' or not period:
            continue
        alike = [d for d in usable if resembles(d, signal)]
        for i, a in enumerate(alike):
            for b in alike[i + 1:]:
                gap = abs(b['mid_btjd'] - a['mid_btjd'])
                cycles = round(gap / period)
                if cycles in (1, 2) and abs(gap - cycles * period) < .02 * cycles * period:
                    marked.update((a['mid_btjd'], b['mid_btjd']))
    return marked


def known_periods(group, signals):
    """Catalogued planets a pair or train belongs to, and catalogued period ÷ this period for aliases.

    A period within 1% of a catalogued period, or twice or half it, refines that
    planet's timing. A catalogued period n ≥ 3 times this period (within 1%) is
    an alias the dips resolve when the catalogued transit lies on this ephemeris,
    within the duration plus three times the catalogued epoch's uncertainty, and
    the dips look like that planet.
    """
    period, names, ratios = group['best_period_days'], [], {}
    probe = {'duration_hours': group['duration_hours'], 'depth': group['depth_ppm'] / 1e6}
    for signal in signals:
        listed = signal.get('period_days')
        if signal['kind'] != 'transit' or not listed or signal['name'] in names:
            continue
        if any(abs(period / (listed * ratio) - 1) < .01 for ratio in (1, 2, .5)):
            names.append(signal['name'])
            continue
        n = round(listed / period)
        if n < 3 or abs(listed / (n * period) - 1) > .01 or not resembles(probe, signal):
            continue
        offset = (signal['epochs_btjd'][0] - group['dips'][0] + period / 2) % period - period / 2
        if abs(offset) < group['duration_hours'] / 24 + 3 * (signal.get('epoch_error_days') or .1):
            names.append(signal['name'])
            ratios[signal['name']] = n
    return names, ratios


def segment_edges(times, segment):
    edges = []
    for value in np.unique(segment):
        t = times[segment == value]
        edges += [t[0], t[-1]]
    return np.array(edges)


def merge(dips):
    """Strongest first; a weaker dip overlapping a stronger one is the same event."""
    chosen = []
    for dip in sorted(dips, key=lambda d: -d['snr']):
        if all(abs(dip['mid_btjd'] - other['mid_btjd']) > max(dip['duration_hours'], other['duration_hours']) / 24 for other in chosen):
            chosen.append(dip)
    return chosen


def _scan_groups(t, f, r, seg, clear, threshold, step):
    """Detrend once per duration group, then search dips and, for the false-alarm reference, brightenings."""
    dips, mirror, products = [], [], {}
    for window, durations in GROUPS:
        residual = f / flatten(t, f, seg, clear, window) - 1
        raw_residual = r / flatten(t, r, seg, clear, window) - 1
        sigma, beta = noise(residual, seg, clear & np.isfinite(residual), durations, step)
        safe = np.nan_to_num(residual)
        for dip in find_dips(t, safe, seg, sigma, beta, threshold, durations, step):
            dips.append({**dip, 'window_days': window})
        mirror += find_dips(t, -safe, seg, sigma, beta, threshold * .7, durations, step)
        products[window] = {'residual': safe, 'raw_residual': np.nan_to_num(raw_residual), 'sigma': sigma, 'beta': beta, 'step': step}
    return merge(dips), merge(mirror), products


def analyze(times, flux, raw, sectors, signals=(), binary_period=None, threshold=THRESHOLD):
    """Search one star's stitched light curve. Arrays are cadence-level and BTJD-timed.

    ``signals`` are catalogued transits or eclipses to remove. ``binary_period``
    divides out the folded out-of-eclipse shape first. Each dip is measured on
    the detrending of its own duration group. The same search on inverted flux
    is the per-star false-alarm reference: a real dip must stand above the
    star's own brightenings.
    """
    order = np.argsort(times)
    times, flux, raw, sectors = times[order], flux[order], raw[order], sectors[order]
    binned = bin_curve(times, flux, raw, sectors)
    masked = known_windows(binned['time'], signals)
    keep = ~masked & np.isfinite(binned['flux']) & np.isfinite(binned['raw'])
    t, f, r, sec, step = (binned[key][keep] for key in ('time', 'flux', 'raw', 'sector', 'step'))
    seg = segments(t, sec)
    everything = np.ones(len(t), dtype=bool)
    if binary_period:
        f, r = remove_phase_model(t, f, binary_period, everything), remove_phase_model(t, r, binary_period, everything)
    dips, mirror, products = _scan_groups(t, f, r, seg, everything, threshold, step)
    if dips:
        # Refit each trend with the dips masked so their depths are not eroded, then re-measure.
        clear = everything.copy()
        for dip in dips:
            clear &= np.abs(t - dip['mid_btjd']) > dip['duration_hours'] / 24
        dips, mirror, products = _scan_groups(t, f, r, seg, clear, threshold, step)
    # A dip's own shoulders look bright against a baseline that includes the dip; skip them.
    mirror = [m for m in mirror if all(abs(m['mid_btjd'] - d['mid_btjd']) > (m['duration_hours'] + d['duration_hours']) / 24 + .25 for d in dips)]
    mirror_max = max((m['snr'] for m in mirror), default=0.)
    edges = segment_edges(t, seg)
    for dip in dips:
        product = products[dip['window_days']]
        dip['flags'] = vet(dip, t, product['residual'], product['raw_residual'], seg, product['sigma'], edges, product['beta'], step)
        dip['sector'] = int(sec[dip['index']])
        if dip['snr'] < 1.2 * mirror_max:
            dip['flags'].append('like-noise')
        if dip['depth'] > .03:
            dip['flags'].append('eclipse-depth')
        if binary_period and repeats(dip, t, product, seg, binary_period):
            dip['flags'].append('binary-period')
        if near_eclipse(dip, signals):
            dip['flags'].append('eclipse-phase')
        if known_transit(dip, signals):
            dip['flags'].append('known-planet')
    return {'time': t, 'flux': f, 'raw': r, 'sector': sec, 'segment': seg, 'step': step, 'products': products, 'dips': dips[:MAX_EVENTS * 2],
            'mirror_max_snr': mirror_max, 'masked_fraction': float(masked.mean()) if len(masked) else 0.}


# Pairs and trains ---------------------------------------------------------------

SEVERE = {'step', 'not-in-sap', 'eclipse-depth', 'binary-period', 'eclipse-phase', 'known-planet'}


def groups(result, star=None, moment=None):
    """Dips that could be one planet: pairs (two dips) and trains (three or more).

    Two dips with similar depth and duration are tested at every period gap/n
    down to max(1 d, 2 durations), at most 1,000 values. A period is ruled out
    when a covered predicted transit has deficit + 3σ below half the dips' depth.
    A covered prediction above half the depth at 3σ is another dip, making a train.
    Duration fit compares the dip duration with a central transit on a circular
    orbit around the star (TIC radius and log g).
    """
    t, seg = result['time'], result['segment']
    dips = [d for d in result['dips'] if not SEVERE & set(d['flags'])]
    found = []
    # Widest gaps first: the longest baseline gives the most precise period for a train.
    pairs = sorted(((a, b) for i, a in enumerate(dips) for b in dips[i + 1:]), key=lambda ab: -abs(ab[0]['mid_btjd'] - ab[1]['mid_btjd']))
    for a, b in pairs:
        first, second = sorted((a, b), key=lambda d: d['mid_btjd'])
        ratio = second['depth'] / first['depth'] if first['depth'] > 0 else 0
        stretch = second['duration_hours'] / first['duration_hours']
        if not (.5 <= ratio <= 2 and .6 <= stretch <= 1.67):
            continue
        hours = min(first['duration_hours'], second['duration_hours'])
        product = result['products'][next(w for w, ds in GROUPS if hours in ds)]
        depth = (first['depth'] + second['depth']) / 2
        gap = second['mid_btjd'] - first['mid_btjd']
        smallest = max(1., 2 * hours / 24)
        if any(g['kind'] == 'train' and _fits(g, first) and _fits(g, second) for g in found):
            continue  # already explained by a train found from another pair
        ns = np.arange(1, min(MAX_PERIODS, int(gap / smallest)) + 1)
        if not len(ns):
            continue
        periods = gap / ns
        # Every predicted transit for every candidate period, measured in one pass.
        lows = np.floor((t[0] - first['mid_btjd']) / periods).astype(int)
        highs = np.ceil((t[-1] - first['mid_btjd']) / periods).astype(int)
        counts = highs - lows + 1
        owner = np.repeat(np.arange(len(ns)), counts)
        cycles = np.arange(counts.sum()) - np.repeat(np.cumsum(counts) - counts, counts) + np.repeat(lows, counts)
        keep = (cycles != 0) & (cycles != ns[owner])
        owner, cycles = owner[keep], cycles[keep]
        box = box_at(t, product['residual'], seg, product['sigma'], product['beta'], hours, first['mid_btjd'] + cycles * periods[owner],
                     step=result['step'])
        covered = box['covered']
        absent = np.bincount(owner, covered & (box['depth'] + 3 * box['error'] < depth / 2), len(ns)) > 0
        present = np.bincount(owner, covered & (box['depth'] - 3 * box['error'] > depth / 2), len(ns)).astype(int)
        seen = np.bincount(owner, covered, len(ns)).astype(int)
        excluded = int(absent.sum())
        shortest = float(periods[-1])
        survivors = [{'n': int(n), 'period_days': float(period), 'transits_seen': int(extra) + 2, 'covered': int(c)}
                     for n, period, out, extra, c in zip(ns, periods, absent, present, seen) if not out]
        if not survivors:
            continue
        kind = 'train' if any(sv['transits_seen'] > 2 for sv in survivors) else 'pair'
        best = max(survivors, key=lambda sv: (sv['transits_seen'], sv['period_days']))
        found.append({'kind': kind, 'dips': [first['mid_btjd'], second['mid_btjd']], 'gap_days': gap,
                      'depth_ppm': depth * 1e6, 'duration_hours': hours, 'excluded': excluded,
                      'survivors': survivors, 'shortest_checked_days': shortest,
                      'truncated': gap / (MAX_PERIODS + 1) >= smallest,
                      'best_period_days': best['period_days'], 'best_transits': best['transits_seen']})
    # A train found from several pairs is reported once, by its longest surviving period.
    unique = []
    for group in sorted(found, key=lambda g: (-g['best_transits'], g['gap_days'])):
        if group['kind'] == 'train' and any(other['kind'] == 'train' and abs(other['best_period_days'] - group['best_period_days']) / group['best_period_days'] < .01
                                            for other in unique):
            continue
        unique.append(group)
    # Each dip is reviewed in one group: trains with the most dips first, then pairs whose
    # dips carry the fewest flags and are strongest.
    for group in unique:
        group['members'] = sorted(d['mid_btjd'] for d in dips if group['kind'] == 'train' and _fits(group, d)) or group['dips']
    by_time = {d['mid_btjd']: d for d in dips}
    def quality(group):
        members = [by_time[m] for m in group['members'] if m in by_time]
        return (group['kind'] != 'train', -group['best_transits'], sum(len(d['flags']) for d in members),
                -min((d['snr'] for d in members), default=0))
    chosen, used = [], set()
    for group in sorted(unique, key=quality):
        if used.isdisjoint(group['members']):
            chosen.append(group)
            used.update(group['members'])
    unique = chosen
    moment = moment if moment is not None else _now_btjd()
    for group in unique:
        group['survivors'] = [describe_period(row, group, star or {}, moment) for row in lead_with_best(group, group['survivors'])]
        group['best_transits'] = group['survivors'][0]['transits_seen']
    return unique


def lead_with_best(group, periods):
    """The group's own period first, credited with every dip it fits, then the others; 30 rows at most.

    Periods are tested from the widest gap down, so a train's period can lie
    hundreds of rows into the list and would otherwise be cut.
    """
    best = group['best_period_days']
    dips = max(group['best_transits'], len(group.get('members') or []))
    row = next((p for p in periods if abs(p['period_days'] / best - 1) < 1e-9), None) or \
        {'n': round(group['gap_days'] / best), 'period_days': best, 'transits_seen': dips, 'covered': None}
    row['transits_seen'] = max(row['transits_seen'], dips)
    return [row] + [p for p in periods if p is not row][:29]


def describe_period(row, group, star, moment):
    """Duration fit (TIC radius and log g, circular orbit) and the next two predicted transits."""
    from .toi_followup import circular_duration, utc
    expected = circular_duration(row['period_days'], star.get('radius'), star.get('logg'), group['depth_ppm'])
    row['duration_ratio'] = group['duration_hours'] / expected if expected else None
    first = math.ceil((moment - group['dips'][0]) / row['period_days'])
    mids = group['dips'][0] + np.arange(first, first + 2) * row['period_days'] + 2457000
    row['next'] = [{'mid_bjd_tdb': float(m), 'mid_utc': u} for m, u in zip(mids, utc(mids, star.get('ra'), star.get('dec')))]
    return row


def _fits(group, dip):
    period = group['best_period_days']
    offset = (dip['mid_btjd'] - group['dips'][0] + period / 2) % period - period / 2
    return abs(offset) < group['duration_hours'] / 24


def _now_btjd():
    from .toi_followup import now_bjd
    return now_bjd() - 2457000


# Catalogues -------------------------------------------------------------------

TAP = 'https://exoplanetarchive.ipac.caltech.edu/TAP/sync'
TOI_QUERY = 'select tid,toi,tfopwg_disp,pl_tranmid,pl_tranmiderr1,pl_orbper,pl_orbpererr1,pl_trandurh,pl_trandep,st_tmag,st_rad,st_logg from toi'
PLANET_QUERY = ('select tic_id,pl_name,pl_tranmid,pl_tranmiderr1,pl_orbper,pl_orbpererr1,pl_trandur,sy_tmag '
                'from pscomppars where tran_flag=1 and pl_orbper is not null')
VIZIER = 'https://tapvizier.cds.unistra.fr/TAPVizieR/tap/sync'
BINARY_QUERY = 'SELECT TIC,Tmag,BJD0,Per,Morph,"Wp-pf","Ws-pf","Phis-pf","Wp-2g","Ws-2g","Phis-2g" FROM "J/ApJS/258/16/tess-ebs"'
DETACHED = .6  # TESS-EBs morphology: below this the eclipses are separated by flat light
LOOSE_DAYS = .25  # three-sigma timing beyond this flags leftover transits instead of masking


def _float(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _rows(content):
    import csv, io
    return list(csv.DictReader(io.StringIO(content.decode('utf-8-sig'))))


def parse_catalogs(toi_bytes, planet_bytes, binary_bytes):
    """Known transits and eclipses by TIC, in BTJD with widths in days."""
    planets, binaries, tmag, star = {}, {}, {}, {}
    def tic(value):
        digits = ''.join(ch for ch in str(value or '') if ch.isdigit())
        return str(int(digits)) if digits else None
    for row in _rows(toi_bytes):
        target, epoch, period, hours = tic(row.get('tid')), _float(row.get('pl_tranmid')), _float(row.get('pl_orbper')), _float(row.get('pl_trandurh'))
        if not target or epoch is None or not hours:
            continue
        planets.setdefault(target, []).append({
            'name': f'TOI-{row["toi"]}', 'kind': 'TOI', 'disposition': row.get('tfopwg_disp') or None,
            'epoch_btjd': epoch - 2457000, 'period_days': period if period and period > 0 else None,
            'duration_hours': hours, 'epoch_error_days': _float(row.get('pl_tranmiderr1')),
            'period_error_days': _float(row.get('pl_orbpererr1')), 'depth_ppm': _float(row.get('pl_trandep'))})
        if _float(row.get('st_tmag')) is not None:
            tmag[target] = _float(row['st_tmag'])
        star[target] = {'radius': _float(row.get('st_rad')), 'logg': _float(row.get('st_logg'))}
    for row in _rows(planet_bytes):
        target, epoch, period, hours = tic(row.get('tic_id')), _float(row.get('pl_tranmid')), _float(row.get('pl_orbper')), _float(row.get('pl_trandur'))
        if not target or epoch is None or not period or not hours:
            continue
        planets.setdefault(target, []).append({
            'name': row['pl_name'], 'kind': 'planet', 'disposition': 'KNOWN', 'epoch_btjd': epoch - 2457000,
            'period_days': period, 'duration_hours': hours, 'epoch_error_days': _float(row.get('pl_tranmiderr1')),
            'period_error_days': _float(row.get('pl_orbpererr1')), 'depth_ppm': None})
        if target not in tmag and _float(row.get('sy_tmag')) is not None:
            tmag[target] = _float(row['sy_tmag'])
    for row in _rows(binary_bytes):
        target, epoch, period, morph = tic(row.get('TIC')), _float(row.get('BJD0')), _float(row.get('Per')), _float(row.get('Morph'))
        if not target or epoch is None or not period:
            continue
        width = _float(row.get('Wp-pf')) or _float(row.get('Wp-2g'))
        second_width = _float(row.get('Ws-pf')) or _float(row.get('Ws-2g'))
        second_phase = _float(row.get('Phis-pf')) or _float(row.get('Phis-2g'))
        binaries[target] = {'period_days': period, 'epoch_btjd': epoch if epoch < 2e6 else epoch - 2457000, 'morph': morph,
                            'primary_width': width, 'secondary_width': second_width, 'secondary_phase': second_phase}
        if _float(row.get('Tmag')) is not None:
            tmag.setdefault(target, _float(row['Tmag']))
    return {'planets': planets, 'binaries': binaries, 'tmag': tmag, 'star': star}


def cached_binaries():
    """The eclipsing-binary catalogs Dips uses, from their last download and never fetching:
    (catalog name, binaries by TIC) for TESS-EBs, then the full-frame additions."""
    import hashlib
    from . import hunt_catalog
    from .archive import _read_cached_json, root
    found = []
    for key, catalog in (('hunt-catalogs:' + VERSION, 'TESS EB catalog'), ('hunt-catalogs:' + hunt_catalog.VERSION, 'TESS full-frame EB catalog')):
        path = root() / 'cache' / (hashlib.sha256(key.encode()).hexdigest() + '.json')
        try:
            stat = path.stat()
            found.append((catalog, _read_cached_json(str(path), stat.st_mtime_ns, stat.st_size)['binaries']))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def catalogued_binary(tic, period_days=None):
    """The star's entry in the eclipsing-binary catalogs: context for reviewers and, at a
    harmonic of a signal's period, the consensus that the signal is that binary. TESS-EBs also
    lists about 6% of confirmed TOI planets at their own period (docs/second-look.md)."""
    from . import hunt_catalog
    for catalog, binaries in cached_binaries():
        entry = binaries.get(str(tic))
        if not entry or not entry.get('period_days'):
            continue
        period = entry['period_days']
        ratio = next((k for k in (1, 2, .5, 3, 1 / 3) if period_days and abs(period / (k * period_days) - 1) < .01), None)
        url = (f'https://tessebs.villanova.edu/{int(tic)}' if catalog == 'TESS EB catalog'
               else f'https://vizier.cds.unistra.fr/viz-bin/VizieR-5?-source={hunt_catalog.TABLE}&TIC={int(tic)}')
        return {'catalog': catalog, 'period_days': period, 'period_ratio': ratio, 'url': url}
    return None


def binary_text(binary):
    """'TESS EB catalog: eclipsing binary at 1.5772 d, twice this period'"""
    words = {1: 'this period', 2: 'twice this period', .5: 'half this period', 3: '3× this period', 1 / 3: 'a third of this period'}
    ratio = binary.get('period_ratio')
    return f"{binary['catalog']}: eclipsing binary at {binary['period_days']:.4f} d" + (f', {words[ratio]}' if ratio in words else '')


def catalogs():
    from .archive import cached_json, request_bytes
    from . import hunt_catalog
    from .vizier_catalog import table_csv
    def fetch():
        toi = request_bytes(TAP, params={'query': TOI_QUERY, 'format': 'csv'}, max_bytes=32 * 1024**2, timeout=120)
        planets = request_bytes(TAP, params={'query': PLANET_QUERY, 'format': 'csv'}, max_bytes=32 * 1024**2, timeout=120)
        binaries = table_csv(BINARY_QUERY, 'J/ApJS/258/16/tess-ebs',
            ['TIC', 'Tmag', 'BJD0', 'Per', 'Morph', 'Wp-pf', 'Ws-pf', 'Phis-pf', 'Wp-2g', 'Ws-2g', 'Phis-2g'])
        return {**parse_catalogs(toi, planets, binaries), 'checked_at': time.time()}
    # An unavailable extension must not stop the established campaigns. Keep
    # its cache independent so a failed optional fetch is retried after an hour.
    import copy
    data = copy.deepcopy(cached_json('hunt-catalogs:' + VERSION, 86400, fetch))
    def additional():
        content = table_csv(hunt_catalog.QUERY, hunt_catalog.TABLE,
            ['TIC', 'Tmag', 'Per', 'T0-pri', 'Dur-pri', 'T0-sec', 'Phase', 'Dur-sec'])
        extension = {'binaries': {}, 'tmag': {}}
        evidence = {**hunt_catalog.extend(extension, content), 'query': hunt_catalog.QUERY}
        return {**extension, 'evidence': evidence, 'checked_at': time.time()}
    try:
        def optional():
            try:
                return additional()
            except Exception:
                log.warning('Additional binary catalog unavailable; retaining the original campaigns', exc_info=True)
                return {'evidence': {'status': 'unavailable', 'version': hunt_catalog.VERSION},
                        'binaries': {}, 'tmag': {}, 'checked_at': time.time()}
        extra = cached_json('hunt-catalogs:' + hunt_catalog.VERSION, 3600, optional)
        added = {k: v for k, v in extra['binaries'].items() if k not in data['binaries']}
        data['binaries'].update(added)
        for tic in added:
            if tic in extra['tmag']:
                data['tmag'].setdefault(tic, extra['tmag'][tic])
        data['additional_binaries'] = {**extra['evidence'], 'added_to_campaign': len(added)}
        data['checked_at'] = max(data['checked_at'], extra['checked_at'])
    except Exception:
        log.warning('Additional binary catalog unavailable; retaining the original campaigns', exc_info=True)
        data['additional_binaries'] = {'status': 'unavailable', 'version': hunt_catalog.VERSION}
    return data


def mask_signals(tic, data, span):
    """Windows to remove for one star: every catalogued transit, and a binary's two eclipses.

    Planet windows cover 0.75 durations each side plus three times the timing
    uncertainty at the middle of the data. Every precise entry is masked, because
    a planet's TOI and composite-table entries can disagree; an entry uncertain by
    more than 0.25 days is not masked (it would hide good data) and dips near its
    predicted transits are flagged as a known planet instead. Eclipse windows cover 1.5 catalogued half-widths
    plus 0.05 days for eclipse-timing variations.
    """
    start, end = span
    middle = (start + end) / 2
    signals = []
    # A planet listed as a TOI and as a confirmed planet is masked by both entries: the
    # composite table can pair an epoch and a period from different papers.
    planets = data['planets'].get(tic, [])
    for planet in planets:
        period, epoch = planet['period_days'], planet['epoch_btjd']
        sigma = .1
        if planet['epoch_error_days'] is not None and (not period or planet['period_error_days'] is not None):
            cycles = abs(middle - epoch) / period if period else 0
            sigma = math.hypot(planet['epoch_error_days'], cycles * (planet['period_error_days'] or 0))
        signals.append({'name': planet['name'], 'kind': 'transit', 'period_days': period, 'epochs_btjd': [epoch],
                        'half_width_days': .75 * planet['duration_hours'] / 24 + 3 * sigma, 'timing_sigma_days': sigma,
                        'epoch_error_days': planet['epoch_error_days'],
                        'duration_days': planet['duration_hours'] / 24, 'depth_ppm': planet.get('depth_ppm'), 'mask': 3 * sigma <= LOOSE_DAYS})
    binary = data['binaries'].get(tic)
    if binary:
        period = binary['period_days']
        primary = (binary['primary_width'] or .05) * period / 2
        epochs = [binary['epoch_btjd']]
        signals.append({'name': 'Primary eclipse', 'kind': 'eclipse', 'period_days': period, 'epochs_btjd': epochs,
                        'half_width_days': 1.5 * primary + .05})
        # Without a catalogued secondary, phase 0.5 (a circular orbit) is masked as well.
        phase = binary['secondary_phase']
        if phase is None or min(phase % 1, 1 - phase % 1) < .05:
            phase = .5  # a secondary catalogued on top of the primary is not usable
        secondary = (binary['secondary_width'] or binary['primary_width'] or .05) * period / 2
        signals.append({'name': 'Secondary eclipse', 'kind': 'eclipse', 'period_days': period,
                        'epochs_btjd': [binary['epoch_btjd'] + phase * period], 'half_width_days': 1.5 * secondary + .05})
    return signals


# Campaigns --------------------------------------------------------------------

CAMPAIGNS = {'systems': 'Known systems', 'binaries': 'Eclipsing binaries'}
SECTOR_LIMIT = 30
CUTOUTS = 6
RETRY_DAYS = 7
REASONS = ('systematics', 'variability', 'eclipse', 'other')
log = logging.getLogger(__name__)
_thread: threading.Thread | None = None
_lock = threading.Lock()
_targets: dict = {}
_idle_until = 0.


def folder():
    from .archive import root
    path = root() / 'hunt'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _index():
    db = sqlite3.connect(folder() / 'index.sqlite3', timeout=30)
    db.executescript('''create table if not exists stars(tic text, campaign text, state text, checked_at real, version text,
            sectors integer, dips integer, error text, tmag real, primary key(tic, campaign));
        create table if not exists dips(id text primary key, tic text, campaign text, mid real, duration real, depth real,
            snr real, flags text, category integer, grouped text, tmag real, checked_at real, group_id text, lead integer,
            members integer, period real);
        create index if not exists queue on dips(campaign, category, snr);''')
    return db


def _decisions():
    db = sqlite3.connect(folder() / 'decisions.sqlite3', timeout=30)
    db.execute('create table if not exists decisions(owner text, dip text, decision text, reason text, updated real, primary key(owner, dip))')
    return db


def targets(campaign, data=None):
    """Stars to search, brightest first.

    Known systems: hosts of PC, APC, CP or KP TOIs and of confirmed planets,
    except catalogued binaries. Eclipsing binaries: detached TESS-EBs systems
    (morphology below 0.6) with periods of at least a day.
    """
    data = data or catalogs()
    if campaign == 'systems':
        hosts = {t for t, ps in data['planets'].items()
                 if any(p['disposition'] in ('PC', 'APC', 'CP', 'KP', 'KNOWN') for p in ps)} - set(data['binaries'])
    elif campaign == 'binaries':
        hosts = {t for t, b in data['binaries'].items()
                 if ((b['morph'] if b['morph'] is not None else 1) < DETACHED
                     or b.get('measured_eclipse_windows')) and b['period_days'] >= 1}
    else:
        raise ValueError('Unknown campaign.')
    ordered = sorted(hosts, key=lambda t: (data['tmag'].get(t) or 99, int(t)))
    if campaign != 'binaries':
        return ordered
    # Published transiting circumbinaries orbit binaries longer than ~7 days.
    # Spend three admissions there for each short-binary admission, retaining
    # exploration of unusual systems. This is a resource allocation, not a
    # planet probability or a new detection/disposition threshold.
    long = [t for t in ordered if data['binaries'][t]['period_days'] >= 7]
    short = [t for t in ordered if data['binaries'][t]['period_days'] < 7]
    scheduled = []
    for offset in range(max((len(long) + 2) // 3, len(short))):
        scheduled.extend(long[3 * offset:3 * offset + 3])
        scheduled.extend(short[offset:offset + 1])
    return scheduled


def dip_id(tic, campaign, mid):
    return str(uuid5(NAMESPACE_URL, f'exoplanet-world:hunt:{VERSION}:{campaign}:{tic}:{mid:.3f}'))


def category(dip, grouped):
    """Review order: trains, pairs, clean single dips, flagged dips; severe flags last."""
    if SEVERE & set(dip['flags']):
        return 4
    if dip['flags']:
        return 3  # any flag, including a known planet's period, follows every clean dip
    if grouped == 'train':
        return 0
    if grouped == 'pair':
        return 1
    return 2


def _points(rows, digits):
    return [[round(float(v), d) for v, d in zip(row, digits)] for row in rows]


def fold(result, group):
    """The group's dips folded at its best period: 10-minute medians within three durations."""
    period, hours = group['best_period_days'], group['duration_hours']
    product = result['products'][next(w for w, ds in GROUPS if hours in ds)]
    t = result['time']
    phase = (t - group['members'][0] + period / 2) % period - period / 2
    near = np.abs(phase) < max(3 * hours / 24, .3)
    if not near.any():
        return []
    width = 10 / 1440
    index = np.floor(phase[near] / width).astype(int)
    keys, inverse = np.unique(index, return_inverse=True)
    values = product['residual'][near]
    rows = [((key + .5) * width * 24, 1 + float(np.median(values[inverse == i]))) for i, key in enumerate(keys)]
    return _points(rows, (2, 5))


def harmonic(period, binary):
    """Within 0.5% of 1/4, 1/3, 1/2, 1, 2, 3 or 4 binary periods: where eclipse leaks repeat."""
    return any(abs(period / (binary * ratio) - 1) < .005 for ratio in (.25, 1 / 3, .5, 1, 2, 3, 4))


def cutouts(dip, result):
    """What a reviewer sees: the detrended dip, the raw light curve around it, and its sector."""
    t, mid, hours = result['time'], dip['mid_btjd'], dip['duration_hours']
    product = result['products'][dip['window_days']]
    reach = max(2 * hours / 24, .4)
    near = np.abs(t - mid) < reach
    around = np.abs(t - mid) < 1.
    level = np.median(result['flux'][around]) if around.any() else 1.
    raw_level = np.median(result['raw'][around]) if around.any() else 1.
    sector = result['sector'] == dip['sector']
    overview = []
    if sector.any():
        ts, fs = t[sector], result['flux'][sector] / np.median(result['flux'][sector])
        index = np.floor((ts - ts[0]) / (2 / 24)).astype(int)
        keys, inverse, counts = np.unique(index, return_inverse=True, return_counts=True)
        overview = _points(zip(np.bincount(inverse, ts) / counts, np.bincount(inverse, fs) / counts), (3, 5))
    return {'dip': _points(zip((t[near] - mid) * 24, 1 + product['residual'][near]), (2, 5)),
            'raw': _points(zip((t[around] - mid) * 24, result['flux'][around] / level, result['raw'][around] / raw_level), (2, 5, 5)),
            'sector': overview}


def run(tic, campaign, products=None, star=None, data=None, curves=None):
    """Search one star and return its saved result."""
    from .archive import ArchiveError, host_products, prefetch_products, recent_products, star_details
    from .science import load_curve
    data = data or catalogs()
    skipped = []
    if curves is None:
        available = host_products(tic) if products is None else products
        chosen = recent_products(available, SECTOR_LIMIT) if available else []
        if not chosen:
            return {'version': VERSION, 'tic': tic, 'campaign': campaign, 'state': 'no-data', 'checked_at': time.time(),
                    'error': 'No public TESS light curve.'}
        curves = []
        for path, product in zip(prefetch_products(chosen), chosen):
            try:
                curves.append(load_curve(path, product, tic))
            except ArchiveError as exc:
                skipped.append({'sector': int(product['sequence_number']), 'reason': str(exc)})
    if not curves:
        return {'version': VERSION, 'tic': tic, 'campaign': campaign, 'state': 'no-data', 'checked_at': time.time(),
                'error': 'No usable TESS light curve.', 'skipped': skipped}
    join = lambda key: np.concatenate([c[key] for c in curves])
    times, flux, raw, sectors = join('time'), join('flux'), join('raw'), join('sector')
    signals = mask_signals(tic, data, (float(times.min()), float(times.max())))
    binary = data['binaries'].get(tic) if campaign == 'binaries' else None
    if campaign != 'binaries':
        signals = [s for s in signals if s['kind'] == 'transit']
    result = analyze(times, flux, raw, sectors, signals, binary['period_days'] if binary else None)
    if star is None:
        try:
            star = star_details([tic]).get(tic) or {}
        except ArchiveError:
            star = {}
    found = groups(result, star)
    if binary:
        for group in found:
            if harmonic(group['best_period_days'], binary['period_days']):
                for dip in result['dips']:
                    if any(abs(dip['mid_btjd'] - mid) < .01 for mid in group['members']) and 'binary-period' not in dip['flags']:
                        dip['flags'].append('binary-period')
    for group in found:
        # A period matching a catalogued planet refines that planet's timing or resolves its alias; it is not new.
        group['known'], group['known_ratio'] = known_periods(group, signals)
        if group['known']:
            for dip in result['dips']:
                if any(abs(dip['mid_btjd'] - mid) < .01 for mid in group['members']) and 'known-period' not in dip['flags']:
                    dip['flags'].append('known-period')
    spaced = known_spacing(result['dips'], signals)
    for dip in result['dips']:
        if dip['mid_btjd'] in spaced and 'known-period' not in dip['flags']:
            dip['flags'].append('known-period')
    membership, owner = {}, {}
    for number, group in enumerate(found):
        group['id'] = str(uuid5(NAMESPACE_URL, f'exoplanet-world:hunt-group:{VERSION}:{campaign}:{tic}:{min(group["members"]):.3f}:{group["best_period_days"]:.4f}'))
        group['fold'] = fold(result, group)
        for mid in group['members']:
            if membership.get(round(mid, 3)) != 'train':
                membership[round(mid, 3)] = group['kind']
                owner[round(mid, 3)] = number
    ordered = sorted(result['dips'], key=lambda d: (category(d, membership.get(round(d['mid_btjd'], 3))), -d['snr']))[:MAX_EVENTS]
    dips = []
    for dip in ordered:
        grouped = membership.get(round(dip['mid_btjd'], 3))
        number = owner.get(round(dip['mid_btjd'], 3))
        item = {'id': dip_id(tic, campaign, dip['mid_btjd']), 'mid_btjd': round(dip['mid_btjd'], 4), 'duration_hours': dip['duration_hours'],
                'depth_ppm': round(dip['depth'] * 1e6, 1), 'depth_error_ppm': round(dip['error'] * 1e6, 1), 'snr': round(dip['snr'], 2),
                'sector': dip['sector'], 'flags': dip['flags'], 'sap_ratio': dip.get('sap_ratio'), 'grouped': grouped,
                'category': category(dip, grouped), 'group_id': found[number]['id'] if number is not None else None}
        if item['category'] < 4 and sum('cutout' in d for d in dips) < CUTOUTS:
            item['cutout'] = cutouts(dip, result)
        dips.append(item)
    return {'version': VERSION, 'tic': tic, 'campaign': campaign, 'state': 'done', 'checked_at': time.time(),
            'sectors': sorted({int(s) for s in sectors}), 'skipped': skipped,
            'masked': [{key: s[key] for key in ('name', 'kind', 'period_days', 'epochs_btjd', 'half_width_days')}
                       for s in signals if s.get('mask', True)],
            'unmasked': [{'name': s['name'], 'period_days': s['period_days']} for s in signals if not s.get('mask', True)],
            'masked_fraction': round(result['masked_fraction'], 4), 'binary': binary,
            'additional_binary_catalog': data.get('additional_binaries'),
            'star': {key: star.get(key) for key in ('tmag', 'radius', 'logg', 'teff', 'ra', 'dec')},
            'mirror_max_snr': round(result['mirror_max_snr'], 2), 'dips': dips,
            'groups': [{key: value for key, value in g.items() if key != 'survivors'} | {'periods': g['survivors']} for g in found]}


def save(result):
    path = folder() / 'stars' / result['campaign'] / f'{result["tic"]}.json.gz'
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_bytes(gzip.compress(json.dumps(result, separators=(',', ':'), allow_nan=False).encode()))
    os.replace(temporary, path)
    data_tmag = (result.get('star') or {}).get('tmag')
    with _index() as db:
        db.execute('delete from dips where tic = ? and campaign = ?', (result['tic'], result['campaign']))
        db.execute('insert or replace into stars values (?,?,?,?,?,?,?,?,?)', (
            result['tic'], result['campaign'], result['state'], result['checked_at'], result['version'],
            len(result.get('sectors', [])), len(result.get('dips', [])), result.get('error'), data_tmag))
        by_group = {g['id']: g for g in result.get('groups', [])}
        leads = {}
        for dip in result.get('dips', []):
            if dip.get('group_id'):
                leads.setdefault(dip['group_id'], dip['id'])  # dips are stored best category first, then strongest
        for dip in result.get('dips', []):
            group = by_group.get(dip.get('group_id'))
            lead = 1 if group is None or leads.get(dip['group_id']) == dip['id'] else 0
            db.execute('insert or replace into dips values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
                dip['id'], result['tic'], result['campaign'], dip['mid_btjd'], dip['duration_hours'], dip['depth_ppm'], dip['snr'],
                json.dumps(dip['flags']), dip['category'], dip['grouped'], data_tmag, result['checked_at'], dip.get('group_id'), lead,
                max(len(group['members']), group['best_transits']) if group else 1, group['best_period_days'] if group else None))


def load_star(tic, campaign):
    path = folder() / 'stars' / campaign / f'{tic}.json.gz'
    return json.loads(gzip.decompress(path.read_bytes()))


def carried(state, version, dips):
    """A star searched by a version with the same detection, whose result this version cannot change."""
    return version in SAME_SEARCH and (state == 'no-data' or (state == 'done' and not dips))


def next_target(now=None):
    """The next star to search, alternating campaigns; failed stars are retried after a week.

    Stars with dips from a version in ``SAME_SEARCH`` come first, in target order.
    """
    now = time.time() if now is None else now
    data = catalogs()
    with _index() as db:
        done = {(tic, campaign): (state, checked, version, dips) for tic, campaign, state, checked, version, dips in
                db.execute('select tic, campaign, state, checked_at, version, dips from stars')}
    state = _state()
    order = list(CAMPAIGNS)
    if state.get('last') in order:
        order = order[order.index(state['last']) + 1:] + order[:order.index(state['last']) + 1]
    for campaign in order:
        key = (campaign, data.get('checked_at'))
        if _targets.get(campaign, (None,))[0] != key:
            _targets[campaign] = (key, targets(campaign, data))
            _write_state(targets={**(_state().get('targets') or {}), campaign: len(_targets[campaign][1])})
        waiting = None
        for tic in _targets[campaign][1]:
            previous = done.get((tic, campaign))
            if previous is None:
                waiting = waiting or tic
            elif previous[2] == VERSION:
                if previous[0] == 'failed' and now - previous[1] > RETRY_DAYS * 86400:
                    waiting = waiting or tic
            elif previous[2] in SAME_SEARCH and previous[0] == 'done' and previous[3]:
                return tic, campaign
            elif not carried(previous[0], previous[2], previous[3]):
                waiting = waiting or tic
        if waiting:
            return waiting, campaign
    return None


def _state():
    try:
        return json.loads((folder() / 'state.json').read_text())
    except (OSError, ValueError):
        return {}


def _write_state(**changes):
    from .archive import atomic_json
    atomic_json(folder() / 'state.json', {**_state(), **changes})


def maintain(manager):
    """Start the next star in the background when discovery is running and no reduction needs the CPU.

    Choosing the star can download the catalogues, so it happens on the hunt's own
    thread, never on the supervisor's maintenance pass.
    """
    global _thread
    from .survey import enabled
    if manager.stopping.is_set() or getattr(manager, 'blocked_by_observations', False) or not enabled():
        return False
    with _lock:
        if (_thread is not None and _thread.is_alive()) or time.time() < _idle_until:
            return False
        _thread = threading.Thread(target=_cycle, args=(manager,), name='hunt', daemon=True)
        _thread.start()
    return True


def _cycle(manager):
    global _idle_until
    try:
        target = next_target()
    except Exception:
        log.exception('Hunt could not choose a star')
        _idle_until = time.time() + 600
        return
    if target is None:
        _idle_until = time.time() + 3600  # every campaign is searched; look again hourly
        return
    _work(manager, *target)


def _work(manager, tic, campaign):
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)  # Linux: this thread only
    except (AttributeError, OSError):
        pass
    _write_state(running={'tic': tic, 'campaign': campaign, 'started_at': time.time()}, last=campaign)
    from .archive import ArchiveError
    try:
        result = run(tic, campaign)
    except (ArchiveError, ValueError, OSError) as exc:
        result = {'version': VERSION, 'tic': tic, 'campaign': campaign, 'state': 'failed', 'checked_at': time.time(), 'error': str(exc)}
    except Exception:
        log.exception('Hunt failed for TIC %s', tic)
        result = {'version': VERSION, 'tic': tic, 'campaign': campaign, 'state': 'failed', 'checked_at': time.time(),
                  'error': 'The search could not run.'}
    if getattr(manager, 'blocked_by_observations', False) and result['state'] == 'failed':
        _write_state(running=None)
        return  # a reduction started; retry this star later rather than record the failure
    save(result)
    _write_state(running=None)


# Review -----------------------------------------------------------------------

PAGE_SIZE = 50


def status(owner):
    """Progress per campaign and this reviewer's decisions; never waits on a catalogue download."""
    state = _state()
    counts = {campaign: {'label': label, 'targets': (state.get('targets') or {}).get(campaign), 'searched': 0,
                         'dips': 0, 'review': 0} for campaign, label in CAMPAIGNS.items()}
    with _index() as db:
        rows = db.execute('select campaign, state, version, dips from stars').fetchall()
        for campaign, searched in collections.Counter(c for c, state, version, dips in rows
                                                      if version == VERSION or carried(state, version, dips)).items():
            if campaign in counts:
                counts[campaign]['searched'] = searched
        for campaign, cat, number in db.execute('''select d.campaign, d.category, count(*) from dips d join stars s
                on s.tic = d.tic and s.campaign = d.campaign where s.version = ? group by d.campaign, d.category''', (VERSION,)):
            if campaign in counts:
                counts[campaign]['dips'] += number
                counts[campaign]['review'] += number if cat < 4 else 0
    reviewed = {'keep': 0, 'dismiss': 0}
    with _decisions() as db:
        for decision, number in db.execute('select decision, count(*) from decisions where owner = ? group by decision', (str(owner),)):
            reviewed[decision] = number
    return {'version': VERSION, 'campaigns': counts, 'running': state.get('running'), 'reviewed': reviewed,
            'threshold': THRESHOLD, 'reasons': REASONS}


COLUMNS = 'd.id, d.tic, d.campaign, d.mid, d.duration, d.depth, d.snr, d.flags, d.category, d.grouped, d.tmag, d.group_id, d.members, d.period'
# Only stars searched by this version: older rows wait to be replaced as each star is searched again.
CURRENT = 'from dips d join stars s on s.tic = d.tic and s.campaign = d.campaign'


def _public(row, decision=None):
    keys = ('id', 'tic', 'campaign', 'mid_btjd', 'duration_hours', 'depth_ppm', 'snr', 'flags', 'category', 'grouped', 'tmag',
            'group_id', 'members', 'period_days')
    item = dict(zip(keys, row))
    item['flags'] = json.loads(item['flags'])
    item['decision'] = dict(zip(('decision', 'reason', 'updated_at'), decision)) if decision else None
    item['links'] = {'exofop': f'https://exofop.ipac.caltech.edu/tess/target.php?id={item["tic"]}'}
    return item


def listing(owner, campaign='systems', review='open', hidden=False, after=None, number=1, novel=False):
    if campaign not in CAMPAIGNS:
        raise ValueError('Unknown campaign.')
    if review not in {'open', 'kept', 'dismissed'}:
        raise ValueError('Unknown review state.')
    with _decisions() as db:
        chosen = {row[0]: row[1:] for row in db.execute('select dip, decision, reason, updated from decisions where owner = ?', (str(owner),))}
    with _index() as db:
        # A pair or train is reviewed once, through its strongest dip.
        rows = db.execute(f'select {COLUMNS} {CURRENT} where d.campaign = ? and s.version = ? and d.category <= ? and d.lead = 1 '
                          'order by d.category, d.snr desc, d.id', (campaign, VERSION, 4 if hidden else 3)).fetchall()
    if after is not None:
        position = next((i for i, row in enumerate(rows) if row[0] == str(after)), None)
        rows = rows if position is None else rows[position + 1:]
    wanted = {'kept': 'keep', 'dismissed': 'dismiss'}.get(review)
    selected = [_public(row, chosen.get(row[0])) for row in rows
                if (review == 'open' and row[0] not in chosen) or (wanted and chosen.get(row[0], (None,))[0] == wanted)]
    pending = known = 0
    if novel:
        from .reported_signals import assess, catalog_index, snapshot, unavailable
        index = catalog_index(snapshot())
        for item in selected:
            item['catalog_assessment'] = assess(item, index)
        pending = sum(item['catalog_assessment']['status'] == 'incomplete' for item in selected)
        known = sum(item['catalog_assessment']['status'] == 'known' for item in selected)
        selected = [item for item in selected if item['catalog_assessment']['status'] == 'unmatched']
    start = (number - 1) * PAGE_SIZE
    return {'items': selected[start:start + PAGE_SIZE], 'page': number, 'has_more': len(selected) > start + PAGE_SIZE,
            'total': len(selected), 'catalog_pending': pending, 'previously_reported': known,
            **({'catalog_unavailable': unavailable(index)} if novel else {})}


def saved_overview(star):
    """Reuse retained sector samples without fetching or rerunning the search."""
    sectors = {}
    for dip in star.get('dips', []):
        sector = dip.get('sector')
        points = (dip.get('cutout') or {}).get('sector')
        if sector is not None and points and sector not in sectors:
            sectors[sector] = points
    return [{'sector': sector, 'points': sectors[sector]} for sector in sorted(sectors)]


def cached_mask_catalog():
    """Read the last planet catalog locally; displaying a saved plot never fetches it."""
    import hashlib
    from .archive import _read_cached_json, root
    def read(key):
        path = root() / 'cache' / (hashlib.sha256(key.encode()).hexdigest() + '.json')
        try:
            stat = path.stat()
            return _read_cached_json(str(path), stat.st_mtime_ns, stat.st_size)
        except (OSError, ValueError, KeyError, TypeError):
            return {}
    saved = read('hunt-catalogs:' + VERSION)
    if saved.get('planets'):
        return saved
    # The combined hunt cache can be evicted or fail when the EB provider is
    # unavailable. Reuse independent NASA snapshots already retained by Discovery.
    planets = {}
    for key in ('catalog-v2:nasa-toi', 'catalog-v2:confirmed-all-v3'):
        for row in read(key).get('rows', []):
            epoch, hours, period = (_float(row.get(k)) for k in ('epoch', 'duration_hours', 'period'))
            if epoch is None or not hours or hours <= 0 or not str(row.get('time_reference', '')).upper().startswith('BJD'):
                continue
            tic, name = str(row.get('tic') or ''), row.get('name')
            if not tic or not name:
                continue
            planets.setdefault(tic, []).append({'name': name.replace('TOI ', 'TOI-', 1) if name.startswith('TOI ') else name,
                'epoch_btjd': epoch - 2457000, 'period_days': period if period and period > 0 else None,
                'duration_hours': hours, 'epoch_error_days': _float(row.get('epoch_error_days')),
                'period_error_days': _float(row.get('period_error_days'))})
    return {'planets': planets}


def overview_masks(star, overview):
    """Exact stored windows, saved EB geometry, or explicitly estimated legacy planet windows."""
    masked = star.get('masked', [])
    missing = [m for m in masked if 'epochs_btjd' not in m or 'half_width_days' not in m]
    if not missing:
        return masked
    times = [p[0] for sector in overview for p in sector['points']]
    span = (min(times), max(times)) if times else (0., 0.)
    data = {'planets': {}, 'binaries': {}}
    tic = str(star['tic'])
    if star.get('binary') and star.get('campaign') == 'binaries':
        data['binaries'][tic] = star['binary']
    if times and any(m['kind'] == 'transit' for m in missing):
        data['planets'] = cached_mask_catalog().get('planets', {})
    candidates = mask_signals(tic, data, span)
    result = []
    for saved in masked:
        shown = dict(saved)
        if saved in missing:
            match = next((s for s in candidates if s['name'] == saved['name'] and s['kind'] == saved['kind']
                          and s.get('mask', True) and s['period_days'] == saved['period_days']), None)
            if match:
                shown.update(epochs_btjd=match['epochs_btjd'], half_width_days=match['half_width_days'])
                # Legacy searches lack the original planet ephemeris and full time span.
                if saved['kind'] == 'transit':
                    shown['estimated'] = True
        result.append(shown)
    return result


def detail(owner, identifier):
    with _index() as db:
        row = db.execute(f'select {COLUMNS} {CURRENT} where d.id = ? and s.version = ?', (str(identifier), VERSION)).fetchone()
    if not row:
        raise FileNotFoundError(identifier)
    with _decisions() as db:
        decision = db.execute('select decision, reason, updated from decisions where owner = ? and dip = ?', (str(owner), str(identifier))).fetchone()
    item = _public(row, decision)
    from .reported_signals import assess, catalog_index, snapshot
    item['catalog_assessment'] = assess(item, catalog_index(snapshot(start=False)))
    star = load_star(item['tic'], item['campaign'])
    dip = next((d for d in star['dips'] if d['id'] == item['id']), {})
    mid = dip.get('mid_btjd', item['mid_btjd'])
    related = [g for g in star.get('groups', []) if g.get('id') == dip.get('group_id')] or \
        [g for g in star.get('groups', []) if any(abs(m - mid) < .01 for m in g.get('members', []))]
    others = [{key: d[key] for key in ('id', 'mid_btjd', 'duration_hours', 'depth_ppm', 'snr', 'flags', 'category')}
              | {'has_cutout': bool((d.get('cutout') or {}).get('dip')), 'sector': d.get('sector')}
              for d in star['dips'] if d['id'] != item['id']]
    # Saved searches may lack the group's own period, and their next transits age; both are set when read.
    moment = _now_btjd()
    for group in related:
        group['periods'] = [describe_period(row, group, star.get('star') or {}, moment) for row in lead_with_best(group, group.get('periods') or [])]
        group['best_transits'] = group['periods'][0]['transits_seen']
    overview = saved_overview(star)
    return {**item, 'depth_error_ppm': dip.get('depth_error_ppm'), 'sector': dip.get('sector'), 'sap_ratio': dip.get('sap_ratio'),
            'cutout': dip.get('cutout'), 'overview': overview, 'star': star.get('star'), 'sectors': star.get('sectors'), 'masked': overview_masks(star, overview),
            'unmasked': star.get('unmasked', []),
            'binary': star.get('binary'), 'groups': related, 'others': others, 'checked_at': star.get('checked_at')}


def decide(owner, identifier, action, reason=None):
    if action not in {'keep', 'dismiss', 'reset'}:
        raise ValueError('Choose Keep, Dismiss or Reset.')
    if action == 'dismiss' and reason not in REASONS:
        raise ValueError('Choose a reason.')
    item = detail(owner, identifier)  # 404 for unknown dips
    with _index() as db:
        ids = [row[0] for row in db.execute('select id from dips where group_id = ?', (item['group_id'],))] if item.get('group_id') else []
    ids = sorted(set(ids) | {str(identifier)})  # one decision covers every dip of a pair or train
    with _decisions() as db:
        for dip in ids:
            if action == 'reset':
                db.execute('delete from decisions where owner = ? and dip = ?', (str(owner), dip))
            else:
                db.execute('insert or replace into decisions values (?,?,?,?,?)',
                           (str(owner), dip, action, reason if action == 'dismiss' else None, time.time()))
    return detail(owner, identifier)
