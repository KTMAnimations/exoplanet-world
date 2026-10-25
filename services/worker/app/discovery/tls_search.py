"""Supplemental blind transit-template search using the released TLS engine.

This produces hypotheses, not planet probabilities. The measured flux errors,
cadence selection and preprocessing remain explicit; neither catalog planet
timings nor labels are accepted. Existing BLS hypotheses remain separate.
"""
from importlib.metadata import version
import hashlib
import math
import time

import numpy as np

VERSION = 'tls-hypotheses-2'
TLS_VERSION = '2.0.1'
# Released TLS 2.0.1 search limits, not stellar uncertainty estimates.
NATIVE_STELLAR_BOUNDS = {'R_star': (.13, 3.5), 'M_star': (.1, 1.)}
COLUMNS = ['time_btjd', 'raw_normalized', 'corrected_normalized',
           'detrended_normalized', 'flux_error', 'sector', 'included_in_search']


def dependency():
    import transitleastsquares as tls
    if version('transitleastsquares') != TLS_VERSION:
        raise RuntimeError('This scientific configuration requires TLS ' + TLS_VERSION)
    return tls


def parameters(star, options, *, backend='fused', threads=1):
    from .reports import stellar_inputs
    if set(options) != {'period_min', 'period_max'}:
        raise ValueError('TLS accepts only the declared blind period range.')
    lower, upper = options['period_min'], options['period_max']
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (lower, upper)) or not 0 < lower < upper:
        raise ValueError('TLS needs a finite positive period interval.')
    if backend not in ('fused', 'numba') or type(threads) is not int or not 1 <= threads <= 8:
        raise ValueError('Use a declared exact TLS backend and one to eight threads.')
    stellar = stellar_inputs(star)
    if stellar is None:
        return None
    params = dict(period_min=lower, period_max=upper, backend=backend, use_threads=threads,
                  show_progress_bar=False, verbose=False, n_transits_min=2,
                  oversampling_factor=3, duration_grid_step=1.1, T0_fit_margin=.01,
                  u=[stellar['u1'], stellar['u2']])
    for field, key in (('radius', 'R_star'), ('mass', 'M_star')):
        value, uncertainty = star[field], star.get(field + '_error')
        params[key] = value
        if isinstance(uncertainty, (int, float)) and math.isfinite(uncertainty) and uncertainty > 0:
            params[key + '_min'] = max(.01, value - 3 * uncertainty)
            params[key + '_max'] = value + 3 * uncertainty
        else:
            # Native bounds are not automatically centered on M_star/R_star.
            # In particular M_star_max=1 rejects a measured mass above one
            # solar mass when no uncertainty was supplied. Extend only the
            # violated bound to include the measurement; never invent a sigma
            # or narrow the native interval around an uncertain measurement.
            minimum, maximum = NATIVE_STELLAR_BOUNDS[key]
            if value < minimum:
                params[key + '_min'] = value
            if value > maximum:
                params[key + '_max'] = value
    return params


def search(data, star, options, *, max_signals=6, backend='fused', threads=1,
           checkpoint=lambda *_: None):
    """Keep every finite proposal, including weak ones, and its native metrics.

    Masks cover twice the folded model's support, following the earlier
    SHERLOCK component replay. All proposals remain available for complete
    downstream vetting. A weak search score never becomes a planet rejection.
    """
    if type(max_signals) is not int or not 1 <= max_signals <= 10:
        raise ValueError('Declare one to ten search iterations.')
    rows = np.asarray(data, dtype=float)
    if rows.ndim != 2 or rows.shape[1] != len(COLUMNS):
        raise ValueError('TLS needs the declared seven-column photometry table.')
    selected = rows[:, 6] == 1
    if not np.isin(rows[:, 6], (0, 1)).all():
        raise ValueError('Cadence selection must contain only zero or one.')
    t, flux, errors = (rows[selected, i].copy() for i in (0, 3, 4))
    if (len(t) < 200 or not all(np.isfinite(a).all() for a in (t, flux, errors))
            or np.any(np.diff(t) <= 0) or np.any(flux <= 0) or np.any(errors <= 0)):
        raise ValueError('TLS needs at least200 distinct ordered valid included cadences.')
    params = parameters(star, options, backend=backend, threads=threads)
    output = {'version': VERSION, 'engine': 'transitleastsquares', 'engine_version': TLS_VERSION,
              'input_sha256': hashlib.sha256(np.ascontiguousarray(rows).tobytes()).hexdigest(),
              'input_shape': list(rows.shape), 'columns': COLUMNS,
              'included_cadences': len(t), 'parameters': params, 'max_signals': max_signals,
              'scope': __doc__, 'candidates': [], 'iterations': []}
    if params is None:
        return {**output, 'state': 'not_evaluated', 'reason': 'Physical template search needs stellar properties.'}
    tls = dependency()
    masked = np.zeros(len(t), dtype=bool)
    for rank in range(1, max_signals + 1):
        use = ~masked
        if use.sum() < 200:
            output['stop_reason'] = 'Fewer than200 unmasked cadences remain.'
            break
        started = time.monotonic()
        try:
            result = tls.transitleastsquares(t[use], flux[use], errors[use], verbose=False).power(**params)
            p, epoch, native_duration = float(result.period), float(result.T0), float(result.duration)
            if not all(math.isfinite(v) for v in (p, epoch, native_duration)) or not 0 < native_duration < p:
                output['iterations'].append({'rank': rank, 'state': 'no_fit', 'seconds': time.monotonic() - started})
                output['stop_reason'] = 'TLS did not fit a transit.'
                break
            if not options['period_min'] <= p <= options['period_max']:
                raise ValueError('TLS returned a period outside the declared interval.')
            model = np.asarray(result.model_folded_model)
            phases = np.asarray(result.model_folded_phase)
            support = np.flatnonzero(model < 1)
            duration = float(p * (phases[support[-1]] - phases[support[0]])) if len(support) > 1 else native_duration
            if not 0 < duration < p or not math.isfinite(duration):
                raise ValueError('TLS returned invalid model support.')
            candidate = {'rank': rank, 'period_days': p, 'epoch_btjd': epoch,
                         'epoch_bjd_tdb': epoch + 2457000, 'duration_hours': duration * 24,
                         'depth_ppm': (1 - float(result.depth)) * 1e6,
                         'snr': float(result.snr), 'sde': float(result.SDE),
                         'transits': int(result.distinct_transit_count),
                         'native_duration_hours': native_duration * 24,
                         'search_method': VERSION, '_mask_all': False}
            candidate['search_supported'] = bool(candidate['snr'] >= 5 and candidate['sde'] >= 5 and candidate['transits'] >= 2)
            output['candidates'].append(candidate)
            output['iterations'].append({'rank': rank, 'state': 'fit', 'seconds': time.monotonic() - started,
                                         'searched_cadences': int(use.sum())})
            next_mask = tls.transit_mask(t, p, 2 * duration, epoch)
            if not np.any(next_mask & ~masked):
                output['stop_reason'] = 'The fitted transit adds no new mask.'
                break
            masked |= next_mask
            checkpoint(output)
        except Exception as error:
            output.update(state='partial' if output['candidates'] else 'failed',
                          error=type(error).__name__ + ': ' + str(error), failed_iteration=rank)
            return output
    output['state'] = 'complete'
    return output
