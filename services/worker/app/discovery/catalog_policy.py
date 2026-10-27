"""Event-aware catalog association; period similarity alone is not identity."""
from __future__ import annotations

import math
import numpy as np

VERSION = 'ephemeris-identity-2'


def _number(value, default=None):
    try:
        value = float(value)
        return value if math.isfinite(value) else default
    except (ValueError, TypeError):
        return default


def evaluate_ephemeris_match(candidate, signal, observed_times=None):
    """Compare epochs across observed events, retaining harmonic ambiguity.

    Inputs use BJD_TDB epochs and day units. Errors are one-sigma; catalog
    durations can instead be provided as duration_hours. A timing uncertainty
    larger than an event cannot prove identity. Uncertainties are never treated
    as zero when absent. This is an association screen, not planet validation.
    """
    p = _number(candidate.get('period_days', candidate.get('period')))
    q = _number(signal.get('period', signal.get('period_days')))
    if p is None or p <= 0:
        return None
    if q is None and signal.get('single_event'):
        ep = _number(candidate.get('epoch_bjd_tdb', candidate.get('epoch')))
        eq = _number(signal.get('epoch'))
        duration = (_number(candidate.get('duration_hours'), 0) + _number(signal.get('duration_hours'), 0)) / 48
        if ep is not None and eq is not None and duration > 0:
            offset = abs(((eq - ep + p/2) % p) - p/2)
            if offset <= duration:
                return {**signal, 'match_policy': VERSION, 'match_confidence': 'single_event_association',
                        'identity_confirmed': False, 'epoch_offset_days': offset,
                        'reason': 'A published single transit overlaps a predicted event; period identity is unresolved'}
        return None
    if q is None or q <= 0:
        return None
    ratio = p / q
    harmonic = min((.5, 1., 2.), key=lambda h: abs(ratio / h - 1))
    if abs(ratio / harmonic - 1) >= .01:
        return None
    answer = {**signal, 'period_ratio': ratio, 'harmonic': harmonic,
              'match_policy': VERSION, 'match_confidence': 'period_only',
              'identity_confirmed': False, 'reason': 'Period association only; usable event timing is missing'}
    ep = _number(candidate.get('epoch_bjd_tdb', candidate.get('epoch')))
    eq = _number(signal.get('epoch', signal.get('epoch_bjd_tdb')))
    duration = _number(candidate.get('duration_days')) or (_number(candidate.get('duration_hours'), 0) / 24)
    catalog_duration = _number(signal.get('duration_days')) or (_number(signal.get('duration_hours'), 0) / 24)
    if ep is None or eq is None or duration <= 0:
        return answer
    times = np.asarray(observed_times if observed_times is not None else [ep], dtype=float)
    times = times[np.isfinite(times)]
    if not len(times):
        return answer
    # Only candidate events with data within their event windows participate.
    cycle = np.unique(np.rint((times - ep) / p).astype(np.int64))
    events = ep + cycle * p
    coverage = np.array([np.any(abs(times - event) <= duration) for event in events])
    events, cycle = events[coverage], cycle[coverage]
    if not len(events):
        return answer
    known_cycle = np.rint((events - eq) / q).astype(np.int64)
    offsets = abs(events - (eq + known_cycle * q))
    # An incorrect half-period necessarily predicts intermediate events; that
    # harmonic is retained for review even when a subset of epochs coincides.
    errors = [_number(candidate.get(k)) for k in ('period_error_days', 'epoch_error_days')]
    known_errors = [_number(signal.get(k)) for k in ('period_error_days', 'epoch_error_days')]
    complete_errors = all(v is not None and v >= 0 for v in errors + known_errors)
    timing_error = (np.sqrt(errors[1]**2 + (cycle * errors[0])**2 + known_errors[1]**2 +
                           (known_cycle * known_errors[0])**2) if complete_errors else np.zeros(len(events)))
    event_width = (duration + (catalog_duration or duration)) / 2
    tolerance = event_width + 3 * timing_error
    overlap = offsets <= tolerance
    answer.update(epoch_offset_days=float(np.max(offsets)), timing_tolerance_days=float(np.max(tolerance)),
                  matched_events=int(overlap.sum()), observed_events=len(events),
                  timing_uncertainty_complete=complete_errors)
    if not np.all(overlap):
        answer.update(match_confidence='inconsistent_ephemeris', reason='Similar period but the observed event times do not agree')
    elif harmonic != 1.:
        answer.update(match_confidence='ambiguous_harmonic', reason='Event overlap at a period harmonic; alias identity remains unresolved')
    elif len(events) < 2:
        answer.update(reason='Fewer than two covered events can be compared')
    elif signal.get('time_reference') != 'BJD_TDB' or candidate.get('time_reference', 'BJD_TDB') != 'BJD_TDB':
        answer.update(match_confidence='ephemeris_candidate', reason='Nominal epochs overlap, but the catalog time reference is not explicitly BJD_TDB')
    elif not complete_errors:
        answer.update(match_confidence='ephemeris_candidate', reason='Nominal epochs overlap, but timing uncertainties are incomplete')
    elif np.max(3 * timing_error) > event_width:
        answer.update(match_confidence='ephemeris_candidate', reason='Propagated timing uncertainty exceeds an event width')
    else:
        answer.update(match_confidence='ephemeris', identity_confirmed=True,
                      reason='Equal-period event ephemerides overlap across the observed data within bounded timing uncertainty')
    return answer


def period_matches(period, signals, *, epoch_bjd=None, duration_days=None, observed_times=None,
                   period_error_days=None, epoch_error_days=None):
    candidate = dict(period_days=period, epoch_bjd_tdb=epoch_bjd, duration_days=duration_days,
                     period_error_days=period_error_days, epoch_error_days=epoch_error_days)
    matches = [evaluate_ephemeris_match(candidate, signal, observed_times) for signal in signals]
    return [match for match in matches if match is not None]


# Records and survey entries cache catalog_class; a new version recomputes them once.
CLASS_VERSION = 'catalog-class-3'
PLANET = {'CP', 'KP', 'CONFIRMED', 'CONFIRMED PLANET', 'KNOWN PLANET'}
REJECTED = {'FP', 'FA', 'EB', 'FALSE POSITIVE', 'FALSE ALARM', 'ECLIPSING BINARY'}


def _identities(matches):
    # Saved legacy evidence remains interpretable; newly evaluated associations
    # always carry an explicit identity boolean and cannot inherit this default.
    # identity_confirmed also needs an explicit BJD_TDB label and complete published
    # errors. Catalogs rarely give both, yet when every covered transit falls on the
    # catalogued one at the same period, the signal is that catalogued object.
    return [m for m in matches if m.get('identity_confirmed', 'match_policy' not in m)
            or m.get('match_confidence') == 'ephemeris_candidate']


def _disposition(match):
    return str(match.get('disposition') or '').strip().upper()


def catalog_class(matches):
    if not matches:
        return 'unmatched'
    identities = _identities(matches)
    dispositions = {_disposition(m) for m in identities}
    if any(m.get('source') == 'Confirmed' for m in identities) or dispositions & PLANET:
        return 'confirmed'
    if dispositions & REJECTED:
        return 'rejected'
    return 'unresolved'


def catalog_match(matches):
    """The catalogued object a signal is, for naming it: a planet (its published name
    first), a false positive, then a candidate or pipeline signal at the same ephemeris.
    None when catalogs share only a period."""
    identities = _identities(matches)
    for test in (lambda m: m.get('source') == 'Confirmed', lambda m: _disposition(m) in PLANET,
                 lambda m: _disposition(m) in REJECTED, lambda m: m.get('source') != 'TCE', lambda m: True):
        found = next((m for m in identities if m.get('name') and test(m)), None)
        if found:
            return {'name': found['name'], 'source': found.get('source'),
                    'disposition': 'CP' if found.get('source') == 'Confirmed' else _disposition(found) or None}
    return None


def with_binary(kind, match, binary):
    """'binary' when the eclipsing-binary catalogs list the star at the signal's period or a
    simple multiple and no planet or candidate catalog names the signal: already categorized.
    A planet or candidate catalog keeps its say; the binary catalogs also list some planets."""
    named = bool(match) and match.get('source') not in (None, 'TCE')
    return 'binary' if kind in {'unmatched', 'unresolved'} and not named and binary and binary.get('period_ratio') is not None else kind


def consensus(candidate, binary=None):
    """What the catalogs currently call a signal, and which object."""
    matches = candidate.get('matches', [])
    match = catalog_match(matches)
    return with_binary(catalog_class(matches), match, binary), match


def followup_eligible(candidate, binary=None):
    from .covariance.policy import REVIEW_VERSIONS
    covariance = candidate.get('covariance_review')
    open_question = consensus(candidate, binary)[0] in {'unmatched', 'unresolved'}
    if covariance and covariance.get('version') in REVIEW_VERSIONS:
        return open_question and covariance.get('alert') is True
    return open_question and candidate.get('vetting', {}).get('status') != 'concern'
