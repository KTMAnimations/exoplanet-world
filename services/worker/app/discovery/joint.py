"""Bounded multi-sector ephemeris refinement using Astropy and SciPy.

Original predictions and measurements remain immutable. These are conditional
photometric fits, not source verification or a calibrated planet probability.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import numpy as np
from astropy.modeling.models import Trapezoid1D
from astropy.timeseries import BoxLeastSquares
from scipy.optimize import least_squares
from scipy.signal import find_peaks

from .catalog_policy import followup_eligible, period_matches
from .cadence import read_table, read_curve, curve_exists
from .reports import json_numbers
from .science import bin_series, detrend, phase, search_cadences, credible_companion

MAX_SECTORS = 12
MAX_TRIALS = 200000
POLICY = {
    'version': 'joint-ephemeris-4', 'max_sectors': MAX_SECTORS, 'max_trials_per_signal': MAX_TRIALS,
    'bin_minutes': 5, 'phase_drift_grid_fraction': .1, 'alias_factors': [.5, 1., 2.],
    'similar_fit_delta_chi2': 9, 'minimum_sector_depth_snr': 3, 'minimum_events': 3,
    'uncertainty': 'Local Jacobian covariance, scaled up by reduced chi-square; conditional on the chosen period, independent flux errors and trapezoid model. Correlated noise, transit timing variations and alias uncertainty are not included.',
    'scope': 'Seeded period neighborhoods, not an exhaustive all-period search. Alias and support thresholds are screening heuristics, not calibrated confidence levels. No automatic planet validation or promotion.',
    'exposure': 'Five midpoint subsamples; integration estimated as max(5-minute bin, median native cadence) per sector.',
    'companions': 'Exclude only measured SNR >= 7 and at least two events; preserve overlapping target windows as blended evidence, never erase them through harmonic masking.',
    'proposals': 'Retain the selected timing and its half/double-period hypotheses alongside the eight BLS proposals. Double-period hypotheses test both alternating event sequences.',
    'identifiability': 'SVD null-space projection; unidentified parameters have no covariance or significance. An unobserved sector depth cannot erase identifiable timing in other sectors.',
    'optimizer': 'Use the regularized LSMR trust-region step when an initial sector has no transit support; otherwise retain the original exact solver. This changes the optimization step, not the photometric objective or covariance model.',
    'references': ['https://docs.astropy.org/en/stable/timeseries/bls.html',
        'https://docs.astropy.org/en/stable/api/astropy.modeling.functional_models.Trapezoid1D.html',
        'https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.least_squares.html'],
}


def load_saved(directory, result):
    """Use retained cadences, not a second extraction of the same sector."""
    curves, inputs = {}, []
    original = directory / f"curve-{result['tic']}.npz"
    if not curve_exists(directory, result['tic']):
        original = directory / f"curve-{result['tic']}-covariance.npz"
        if not original.exists():
            return [], []
    if not original.exists():
        original = original.with_suffix('.csv')
    data = read_table(original)
    required = {'time_btjd', 'corrected_normalized', 'detrended_normalized', 'flux_error', 'sector'}
    if not required.issubset(data.dtype.names or ()):
        return [], []  # Legacy evidence remains readable, but cannot be refit.
    for sector in map(int, np.unique(data['sector'])):
        use = data['sector'] == sector
        # The original CSV stores errors after detrending. Recover their scale.
        trend = np.divide(data['corrected_normalized'][use], data['detrended_normalized'][use])
        curves[sector] = {'time': data['time_btjd'][use], 'flux': data['corrected_normalized'][use],
                          'error': data['flux_error'][use] * trend, 'sector': sector}
    inputs.append({'file': original.name, 'sha256': hashlib.sha256(original.read_bytes()).hexdigest(), 'sectors': sorted(curves)})
    # Bounded combined coverage can omit an older seed. Its preserved reference
    # lane still contains independent photons that belong in later joint fits.
    reference = directory / f"curve-{result['tic']}-baseline.npz"
    if reference.exists():
        baseline = read_table(reference)
        added = []
        if required.issubset(baseline.dtype.names or ()):
            for sector in map(int, np.unique(baseline['sector'])):
                if sector in curves:
                    continue
                use = baseline['sector'] == sector
                trend = baseline['corrected_normalized'][use] / baseline['detrended_normalized'][use]
                curves[sector] = {'time': baseline['time_btjd'][use], 'flux': baseline['corrected_normalized'][use],
                                 'error': baseline['flux_error'][use] * trend, 'sector': sector}
                added.append(sector)
        if added:
            inputs.append({'file':reference.name,'sha256':hashlib.sha256(reference.read_bytes()).hexdigest(),'sectors':added})
    files = {file.stem: file for file in sorted(directory.glob(f"heldout-{result['tic']}-*.csv"))}
    files.update({file.stem: file for file in sorted(directory.glob(f"heldout-{result['tic']}-*.npz"))})
    for file in sorted(files.values()):
        sector = int(file.stem.rsplit('-', 1)[1])
        if sector in curves:
            continue
        data = read_table(file)
        curves[sector] = {'time': data['time_btjd'], 'flux': data['corrected_normalized'], 'error': data['flux_error'], 'sector': sector}
        inputs.append({'file': file.name, 'sha256': hashlib.sha256(file.read_bytes()).hexdigest(), 'sectors': [sector]})
    return list(curves.values()), inputs


def prepare(curves, candidate, masks=(), excluded=()):
    rows = []
    for curve in curves:
        t, f, e = (np.asarray(curve[k]) for k in ('time', 'flux', 'error'))
        use = np.isfinite(t) & np.isfinite(f) & np.isfinite(e) & (f > 0) & (e > 0)
        t, f, e = t[use], f[use], e[use]
        if len(t) < 50:
            continue
        order = np.argsort(t)
        t, f, e = t[order], f[order], e[order]
        mask = abs(phase(t, candidate['period_days'], candidate['epoch_btjd'])) < candidate['duration_hours'] / 24
        for transit in masks:
            mask |= abs(phase(t, transit['period'], transit['transit_time'])) < transit['duration'] * 1.5
        exclude = np.zeros(len(t), dtype=bool)
        for transit in excluded:
            exclude |= abs(phase(t, transit['period_days'], transit['epoch_btjd'])) < transit['duration_hours'] / 24
        # Harmonics and overlapping companions cannot erase the very events
        # being refined. Such overlaps remain blended/ambiguous evidence.
        exclude &= abs(phase(t, candidate['period_days'], candidate['epoch_btjd'])) >= candidate['duration_hours'] / 24
        mask |= exclude
        trend = detrend(t, f, np.full(len(t), curve['sector']), 2., mask)
        f, e = f / trend, e / trend
        use = search_cadences(f) & ~exclude
        if np.sum(use) < 50:
            continue
        t, f, e = bin_series(t[use], f[use], e[use])
        rows.append((t, f, e, np.full(len(t), curve['sector'])))
    if not rows:
        raise ValueError('No usable cadences')
    arrays = [np.concatenate([row[i] for row in rows]) for i in range(4)]
    order = np.argsort(arrays[0])
    return [arr[order] for arr in arrays]


def period_peaks(t, f, e, candidate, training_span):
    period, duration = candidate['period_days'], candidate['duration_hours'] / 24
    span = np.ptp(t)
    centers = [period * factor for factor in POLICY['alias_factors']]
    centers += [m['period'] for m in candidate.get('matches', []) if m.get('period')]
    centers = sorted(set(round(float(p), 8) for p in centers if .3 <= p <= 60))
    model = BoxLeastSquares(t, f, e)
    peaks, windows, trials = [], [], 0
    for center in centers:
        # Explore periods whose accumulated drift over the discovery sector is
        # at most two durations, with a minimum 0.2% neighborhood. Not a prior.
        half = max(center * .002, 2 * duration * center / max(training_span, center))
        low, high = max(.3, center - half), min(60., center + half)
        step = duration * low / (10 * span)
        count = max(101, int(np.ceil((high - low) / step)) + 1)
        if trials + count > MAX_TRIALS:
            raise ValueError('Period search exceeds this follow-up budget')
        grid = np.linspace(low, high, count)
        durations = np.array([.5, 1., 1.5]) * duration
        durations = durations[(durations >= 2 * 5 / 1440) & (durations < low * .2)]
        if not len(durations):
            continue
        power = model.power(grid, durations, objective='likelihood', oversample=20)
        indices, _ = find_peaks(power.power, distance=5)
        indices = sorted(set(indices) | {int(np.argmax(power.power))}, key=lambda i: power.power[i], reverse=True)[:2]
        for i in indices:
            peaks.append({key: float(power[key][i]) for key in ('period', 'transit_time', 'duration', 'depth', 'power')} |
                         {'edge': i in {0, count - 1}, 'period_step': step, 'period_min': low, 'period_max': high})
        windows.append({'period_min': low, 'period_max': high, 'trials': count})
        trials += count
    selected = sorted(peaks, key=lambda p: p['power'], reverse=True)[:8]
    # A common-depth box search is only a proposal mechanism. It can prefer a
    # nearby alias when dilution or depth differs between sectors; never discard
    # the timing whose evidence the investigation was asked to measure.
    for factor in POLICY['alias_factors']:
        center = period * factor
        if not .3 <= center <= 60:
            continue
        half = max(center * .002, 2 * duration * center / max(training_span, center))
        epochs = [candidate['epoch_btjd']]
        if factor == 2:
            epochs.append(candidate['epoch_btjd'] + period)
        for epoch in epochs:
            selected.append({'period': center, 'transit_time': epoch, 'duration': duration,
                             'depth': max(1e-5, (candidate.get('depth_ppm') or 1000) / 1e6),
                             'power': 0., 'edge': False, 'period_step': duration * center / (10 * span),
                             'period_min': max(.3, center - half), 'period_max': min(60., center + half),
                             'proposal': 'selected_timing'})
    return selected, windows


def identifiable_covariance(jacobian, chi2):
    """Local covariance only for estimable coordinates of the fitted model.

    A pseudoinverse alone would assign zero variance to a completely unobserved
    depth. Explicit null-space checks keep those rows missing. The SVD cutoff
    follows SciPy's numerical-rank convention; errors retain the existing
    reduced-chi-square inflation and independent-noise assumptions.
    """
    _, singular, vt = np.linalg.svd(jacobian, full_matrices=False)
    keep = singular > np.finfo(float).eps * max(jacobian.shape) * singular[0]
    rank = int(keep.sum())
    covariance = (vt[keep].T / singular[keep]**2) @ vt[keep]
    covariance *= max(1., chi2 / max(1, len(jacobian) - rank))
    estimable = 1 - np.sum(vt[keep]**2, axis=0) < 1e-12
    covariance[~estimable, :] = np.nan
    covariance[:, ~estimable] = np.nan
    return covariance, rank, estimable


def fit_peak(t, f, e, sectors, peak, exposures):
    labels, groups = np.unique(sectors, return_inverse=True)
    p0, duration = peak['period'], peak['duration']
    epoch0 = peak['transit_time'] + round((np.median(t) - peak['transit_time']) / p0) * p0
    cycles = max(1., np.ptp(t) / p0)
    n = len(labels)
    # Scale the period parameter to drift across the baseline for conditioning.
    initial = [0., 0., duration, .2] + [max(1e-5, min(.8, peak['depth']))] * n + [1.] * n
    lower = [-duration, -duration, duration * .5, .02] + [0.] * n + [.8] * n
    upper = [duration, duration, min(duration * 2, p0 * .2), .49] + [.9] * n + [1.2] * n
    exposure = np.array([exposures[int(sector)] for sector in labels])[groups]
    shape_parameters, shape = None, None

    def residual(q):
        nonlocal shape_parameters, shape
        parameters = tuple(q[:4])
        # Numerical Jacobian probes of per-sector depths and offsets reuse
        # exactly the same integrated shape. Keep only this fit's last shape;
        # no rounding, changed arithmetic, model or optimizer is involved.
        if parameters != shape_parameters:
            period, epoch, width, ingress = p0 + q[1] / cycles, epoch0 + q[0], q[2], q[3]
            phases = phase(t, period, epoch)
            # Native long-cadence integrations must not be treated as five minutes.
            shape = np.mean([Trapezoid1D.evaluate(phases + offset, 1., 0., width * (1 - 2 * ingress), 1 / (width * ingress))
                             for offset in [(i / 5 - .4) * exposure for i in range(5)]], axis=0)
            shape_parameters = parameters
        return (np.asarray(q[4+n:])[groups] - np.asarray(q[4:4+n])[groups] * shape - f) / e

    residual(np.asarray(initial))
    unsupported = np.bincount(groups, weights=shape**2, minlength=n) == 0
    # The default exact trust-region solve can stall at a rank-deficient
    # Jacobian when a sector never observes a transit. SciPy's regularized
    # LSMR step handles that null direction without adding a likelihood prior.
    # Keep the established full-rank optimizer unchanged.
    options = {'tr_solver': 'lsmr', 'tr_options': {'regularize': True}} if unsupported.any() else {}
    fit = least_squares(residual, initial, bounds=(lower, upper), x_scale='jac', max_nfev=250, **options)
    if not fit.success or not np.all(np.isfinite(fit.x)):
        raise ValueError('Transit timing fit did not converge')
    chi2 = float(np.dot(fit.fun, fit.fun))
    covariance, rank, estimable = identifiable_covariance(fit.jac, chi2)
    period, epoch, width = p0 + fit.x[1] / cycles, epoch0 + fit.x[0], fit.x[2]
    conditional = None
    boundary = peak['edge'] or not peak['period_min'] < period < peak['period_max']
    if np.isfinite(covariance[:2, :2]).all() and not np.any(fit.active_mask[:4]) and not boundary:
        transform = np.diag([1., 1 / cycles])
        conditional = transform @ covariance[:2, :2] @ transform
    sector_snr = [float(fit.x[4+i] / np.sqrt(covariance[4+i, 4+i])) if covariance[4+i, 4+i] > 0 else None for i in range(n)]
    stats = BoxLeastSquares(t, f, e).compute_stats(period, width, epoch)
    events = int(np.sum(np.asarray(stats['per_transit_count']) >= 3))
    cycle = int(np.floor((t.max() - epoch) / period)) + 1
    next_time = epoch + cycle * period
    next_error = float(np.sqrt(max(0., np.array([1., cycle]) @ conditional @ np.array([1., cycle])))) if conditional is not None else None
    return json_numbers({'period_days': period, 'epoch_btjd': epoch, 'duration_hours': width * 24,
        'period_error_days': np.sqrt(conditional[1, 1]) if conditional is not None else None,
        'epoch_error_days': np.sqrt(conditional[0, 0]) if conditional is not None else None,
        'epoch_period_covariance': conditional, 'chi2': chi2, 'dof': len(t) - rank, 'events': events,
        'sector_depth_snr': dict(zip(map(str, labels.astype(int)), sector_snr)), 'search_boundary': boundary,
        'next_after_data': {'epoch_btjd': next_time, 'error_days': next_error, 'cycle': cycle},
        'fit_model': 'Astropy Trapezoid1D, per-sector depth and offset, SciPy least_squares',
        'fit_parameters': fit.x, 'parameter_covariance': covariance,
        'covariance_rank': rank, 'unidentified_parameters': np.flatnonzero(~estimable),
        'optimizer_solver': 'lsmr' if options else 'exact'})


def refine(curves, candidate, training_span, excluded=()):
    t, f, e, sectors = prepare(curves, candidate, excluded=excluded)
    if len(np.unique(sectors)) < 2:
        return {'rank': candidate['rank'], 'status': 'insufficient', 'reason': 'More than one sector is needed'}
    peaks, windows = period_peaks(t, f, e, candidate, training_span)
    exposures = {int(c['sector']): max(5 / 1440, float(np.median(np.diff(np.sort(np.unique(c['time'])))))) for c in curves if len(c['time']) > 1}
    # Refit one common baseline with all plausible transits protected. Comparing
    # aliases on independently detrended data would invalidate their delta chi2.
    masks = [{k: peak[k] for k in ('period', 'transit_time', 'duration')} for peak in peaks]
    t, f, e, sectors = prepare(curves, candidate, masks, excluded)
    fits = []
    for peak in peaks:
        if any(abs(peak['period'] - old['period_days']) * np.ptp(t) / peak['period'] < peak['duration'] * .25 and
               abs(phase(np.array([peak['transit_time']]), old['period_days'], old['epoch_btjd'])[0]) < peak['duration'] * .25 for old in fits):
            continue
        try:
            fits.append(fit_peak(t, f, e, sectors, peak, exposures))
        except (ValueError, np.linalg.LinAlgError):
            continue
    fits.sort(key=lambda fit: fit['chi2'])
    if not fits:
        return {'rank': candidate['rank'], 'status': 'unavailable', 'reason': 'Timing fit could not finish', 'windows': windows}
    best = fits[0]
    for fit in fits:
        fit['delta_chi2'] = fit['chi2'] - best['chi2']
    supported = sum(snr is not None and snr >= POLICY['minimum_sector_depth_snr'] for snr in best['sector_depth_snr'].values()) >= 2 and best['events'] >= POLICY['minimum_events']
    status = 'insufficient' if not supported else 'ambiguous' if any(f['delta_chi2'] <= POLICY['similar_fit_delta_chi2'] for f in fits[1:]) else 'refined' if best['period_error_days'] is not None else 'uncertain'
    return {'rank': candidate['rank'], 'status': status, 'best': best, 'alternatives': fits[1:], 'windows': windows,
            'sectors': sorted(map(int, np.unique(sectors))), 'integration_days': exposures, 'binned_cadences': len(t), 'detrend_masks': masks, 'excluded_ephemerides': list(excluded), 'refit': True}


def refine_saved(directory: Path, result):
    from .timing_refinement import selected_candidates
    curves, inputs = load_saved(directory, result)
    output = {'policy': POLICY, 'inputs': inputs, 'signals': []}
    training = {p['sector'] for p in result['products']}
    spans = [np.ptp(c['time']) for c in curves if c['sector'] in training]
    if len(curves) > MAX_SECTORS:
        output['reason'] = 'Combined-data budget exceeded'
        return output
    candidates = selected_candidates(result['candidates'])
    for candidate in candidates:
        if not followup_eligible(candidate):
            continue
        try:
            excluded = []
            for earlier in candidates:
                if earlier['rank'] == candidate['rank'] or not credible_companion(earlier):
                    continue
                fitted = next((s['best'] for s in output['signals'] if s['rank'] == earlier['rank'] and s['status'] == 'refined'), earlier)
                excluded.append({k: fitted[k] for k in ('period_days', 'epoch_btjd', 'duration_hours')})
            value = refine(curves, candidate, max(spans, default=27.), excluded)
            if value.get('status') == 'refined' and value.get('best'):
                best = value['best']
                observed = np.concatenate([c['time'] for c in curves]) + 2457000
                value['catalog_associations'] = period_matches(best['period_days'], result.get('known', {}).get('signals', []),
                    epoch_bjd=best['epoch_btjd'] + 2457000, duration_days=best['duration_hours'] / 24,
                    observed_times=observed, period_error_days=best.get('period_error_days'), epoch_error_days=best.get('epoch_error_days'))
        except (ValueError, np.linalg.LinAlgError) as exc:
            value = {'rank': candidate['rank'], 'status': 'unavailable', 'reason': str(exc)}
        output['signals'].append(value)
    return output


def joint_figure(directory, result, candidate, fit, curves):
    """Render through Lightkurve; keep original search figures unchanged."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import astropy.units as u
    from astropy.time import Time
    import lightkurve as lk
    t, f, e, sectors = prepare(curves, candidate, fit['detrend_masks'], fit.get('excluded_ephemerides', ()))
    best = fit['best']
    with plt.style.context(lk.MPLSTYLE):
        fig, ax = plt.subplots(figsize=(10, 4))
        try:
            for sector in np.unique(sectors):
                use = sectors == sector
                lc = lk.LightCurve(time=Time(t[use] + 2457000, format='jd', scale='tdb'), flux=f[use], flux_err=e[use])
                folded = lc.fold(period=best['period_days'] * u.day, epoch_time=Time(best['epoch_btjd'] + 2457000, format='jd', scale='tdb'))
                folded.bin(time_bin_size=max(best['duration_hours'] / 15, 1 / 60) * u.hour).errorbar(ax=ax, marker='.', linestyle='none', label=f'Sector {int(sector)}')
            ax.set_xlim(-best['duration_hours'] / 8, best['duration_hours'] / 8)
            ax.set_xlabel('Time from fitted transit (days)')
            ax.set_ylabel('Relative brightness')
            ax.set_title(f"TIC {result['tic']} · signal {candidate['rank']} · P = {best['period_days']:.7f} days")
            ax.legend(loc='best')
            file = directory / f"figure-{result['tic']}-joint-{candidate['rank']}.png"
            fig.savefig(file, dpi=150, bbox_inches='tight')
        finally:
            plt.close(fig)
    return {'file': file.name, 'label': 'Combined observations', 'package': 'Lightkurve FoldedLightCurve.bin / errorbar', 'sha256': hashlib.sha256(file.read_bytes()).hexdigest()}


def add_joint_report(directory, result):
    """A refit failure must never discard the completed fixed-prediction checks."""
    if not result.get('followup', {}).get('sectors'):
        return
    try:
        joint = refine_saved(directory, result)
        result['followup']['joint'] = joint
    except Exception:
        logging.exception('Combined ephemeris fit failed')
        result['followup']['joint'] = {'policy': POLICY, 'signals': [], 'reason': 'Combined fit unavailable; individual measurements are saved'}


def render_joint_figures(directory, result):
    """Render already saved joint fits without rerunning fitting or vetting."""
    joint = result.get('followup', {}).get('joint', {})
    curves, _ = load_saved(directory, result)
    for fit in joint.get('signals', []):
        if 'best' not in fit or fit.get('figure'):
            continue
        candidate = next((c for c in result['candidates'] if c['rank'] == fit['rank']), None)
        if candidate is not None:
            try:
                fit['figure'] = joint_figure(directory, result, candidate, fit, curves)
            except Exception:
                logging.exception('Combined figure failed')
                fit['figure_error'] = 'Combined figure unavailable; saved numerical measurements are unchanged'
