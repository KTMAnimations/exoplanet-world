"""One-pass WFI measurement quality and geometric transit sampling diagnostics."""

from __future__ import annotations

import hashlib
import heapq
from collections import Counter
from collections.abc import Callable, Iterable

import numpy as np

from .exposure_checks import ExposureChecks
from .models import LightCurve, json_safe

_PERIODS = np.array([0.5, 1, 2, 3, 5, 7, 10, 20, 30])
_PHASES = 1024
_STEPS = _PHASES / _PERIODS
_DURATION = 2.0 / 24
_MAX_GAP = _DURATION / 4
_EPS = 1e-9  # Days. Allow for rounding when differencing absolute JD timestamps.
_MIN_PRIMARY = 12
_MIN_PAIRS = 8
_MIN_BINS = 5
_SAMPLE_LIMIT = 4096
_MAD_SCALE = 1.482602218505602


def _summary(values):
    finite = [x for x in values if x is not None and np.isfinite(x)]
    q = np.percentile(finite, (16, 50, 84)) if finite else (None,) * 3
    return {"count": len(finite), "p16": q[0], "median": q[1], "p84": q[2]}


def _mad(values):
    return _MAD_SCALE * np.median(np.abs(values - np.median(values)))


def _primary(curve, valid):
    """Use the most distinct usable epochs, breaking filter ties by label."""
    if not valid.any():
        return "no_valid_measurements"
    if curve.flux_kind == "difference" and curve.reference_flux is None:
        return "missing_reference"
    raw = curve.direct_flux
    ix = np.flatnonzero(valid & np.isfinite(raw))
    if len(ix) < _MIN_PRIMARY:
        return "too_few_primary_points"

    # Duplicates must not make a less sampled band win. LightCurve is time-sorted.
    time = curve.time[ix]
    if np.any(time[1:] == time[:-1]):
        ix = ix[np.lexsort((curve.error[ix], curve.band[ix], time))]
        t, b = curve.time[ix], curve.band[ix]
        ix = ix[np.r_[True, (t[1:] != t[:-1]) | (b[1:] != b[:-1])]]
    labels = curve.band[ix]
    band = labels[0]
    if not np.all(labels == band):
        names, counts = np.unique(labels, return_counts=True)
        band = names[np.argmax(counts)]
        ix = ix[labels == band]
    if len(ix) < _MIN_PRIMARY:
        return "too_few_primary_points"

    t = curve.time[ix]
    if t[-1] - t[0] > 1e6:
        return "unsupported_span"
    flux = raw[ix]
    baseline = np.median(flux)
    if not np.isfinite(baseline) or baseline <= 0:
        return "invalid_baseline"
    return str(band), t - t[0], flux, baseline, ix


def _bins(t, flux, starts, spans):
    """Mean flux in full, non-overlapping 2 h bins, restarting at every gap."""
    full = np.floor((spans + _EPS) / _DURATION).astype(np.int64)
    total = int(full.sum())
    if total == 0:
        return 0, None

    # Number bins densely across visits, without allocating across empty seasons.
    segments = np.repeat(np.arange(len(starts)), np.diff(np.r_[starts, len(t)]))
    offsets = np.floor((t - t[starts][segments] + _EPS) / _DURATION).astype(np.int64)
    keep = offsets < full[segments]
    base = np.cumsum(full) - full
    ids = base[segments[keep]] + offsets[keep]
    counts = np.bincount(ids, minlength=total)
    sums = np.bincount(ids, weights=flux[keep], minlength=total)
    # The gap cut guarantees at least four midpoints per complete bin, apart
    # from numerical edge cases at exactly 30 min cadence.
    good = counts >= 4
    n = int(good.sum())
    return n, _mad(sums[good] / counts[good]) if n >= _MIN_BINS else None


def _phase_counts(start, end, shift):
    """Count phases with at least two / three events, ignoring unobserved cycles.

    A grid center (m + shift) * period / K is observed iff its integer index m
    lies in one of the disjoint [lo, hi) intervals. Its phase is m modulo K.
    Add whole wraps and residual circular ranges using a difference array.
    """
    hits = np.zeros((len(_PERIODS), 2), dtype=np.int64)
    if not len(start) or end[-1] - start[0] <= _PERIODS[0]:
        return hits
    if len(start) == 1:
        n = np.ceil(end[0] * _STEPS - shift) - np.ceil(start[0] * _STEPS - shift)
        hits[:, 0] = np.clip(n - _PHASES, 0, _PHASES)
        hits[:, 1] = np.clip(n - 2 * _PHASES, 0, _PHASES)
        return hits

    for i, step in enumerate(_STEPS):
        if end[-1] - start[0] <= _PERIODS[i]:
            break
        lo = np.ceil(start * step - shift).astype(np.int64)
        hi = np.ceil(end * step - shift).astype(np.int64)
        first_cycle, first_phase = np.divmod(lo, _PHASES)
        stop_cycle, stop_phase = np.divmod(hi, _PHASES)
        delta = np.bincount(first_phase, minlength=_PHASES) - np.bincount(
            stop_phase, minlength=_PHASES
        )
        events = np.cumsum(delta) + np.sum(stop_cycle - first_cycle)
        hits[i] = np.count_nonzero(events >= 2), np.count_nonzero(events >= 3)
    return hits


def _measure(curve, primary, shift):
    band, t, raw, baseline, ix = primary
    flux = (raw / baseline - 1.0) * 1e6
    dt = np.diff(t)
    short = dt <= _MAX_GAP + _EPS
    pairs = int(short.sum())
    starts = np.r_[0, np.flatnonzero(~short) + 1]
    first = t[starts]
    last = t[np.r_[starts[1:] - 1, len(t) - 1]]
    spans = last - first
    bins, scatter = _bins(t, flux, starts, spans)
    # Require a fully bracketed event. Intervals of zero length carry no mass.
    good = spans > _DURATION + _EPS
    hits = _phase_counts(first[good] + _DURATION / 2, last[good] - _DURATION / 2, shift)
    return {
        "band": band,
        "primary_points": len(t),
        "primary_span_days": t[-1],
        "median_error_ppm": 1e6 * (np.median(curve.error[ix]) / baseline),
        "adjacent_pairs": pairs,
        "adjacent_spacing_minutes": np.median(dt[short]) * 1440 if pairs else None,
        "adjacent_scatter_ppm": _mad(np.diff(flux)[short]) / np.sqrt(2)
        if pairs >= _MIN_PAIRS
        else None,
        "two_hour_bins": bins,
        "two_hour_scatter_ppm": scatter,
        "hits": hits,
    }


def _window(rows, excluded, omitted):
    hits = np.zeros((len(_PERIODS), 2), dtype=np.int64)
    for row in rows:
        hits += row["hits"]
    trials = len(rows) * _PHASES
    return {
        "duration_hours": _DURATION * 24,
        "max_gap_minutes": _MAX_GAP * 1440,
        "phases": _PHASES,
        "phase_grid": "uniform_source_shift",
        "sources": len(rows),
        "excluded_sources": excluded,
        "unsampled_sources": omitted,
        "periods": [
            {
                "period_days": period,
                "trials": trials,
                "two_events": two,
                "three_events": three,
                "two_fraction": two / trials if trials else None,
                "three_fraction": three / trials if trials else None,
            }
            for period, (two, three) in zip(_PERIODS, hits)
        ],
    }


def _rank(source_id):
    # Separate portions of the digest for priority and phase-grid rotation.
    key = hashlib.blake2b(
        source_id.encode(), digest_size=16, person=b"roman-windows-v1"
    ).digest()
    priority = int.from_bytes(key[:8], "big")
    shift = ((int.from_bytes(key[8:], "big") >> 12) + 0.5) / 2**52
    return priority, shift


def _admit(sample, rank):
    return len(sample) < _SAMPLE_LIMIT or rank < -sample[0][0]


def _insert(sample, rank, index, row):
    item = (-rank, index, row)
    if len(sample) < _SAMPLE_LIMIT:
        heapq.heappush(sample, item)
    else:
        heapq.heapreplace(sample, item)


def summarize(
    curves: Iterable[LightCurve], *, cancel: Callable[[], None] | None = None
) -> dict:
    """Summarize one curve per unique source, streaming the input exactly once.

    All-source totals are exact. Two separate bottom-hash samples bound storage
    for native count quantiles and for the eligible-source statistics. No run
    stores a stack of curves or iterates across gaps between visits.
    """
    if cancel:
        cancel()
    sources = measurements = valid_measurements = usable = 0
    excluded = Counter()
    native, selected = [], []
    field = ExposureChecks()
    for curve in curves:
        sources += 1
        measurements += len(curve.time)
        valid = curve.valid
        n = int(valid.sum())
        valid_measurements += n
        rank, shift = _rank(curve.source_id)
        if _admit(native, rank):
            _insert(native, rank, sources, n)
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            field.add(curve, valid, rank)
            primary = _primary(curve, valid)
            if isinstance(primary, str):
                excluded[primary] += 1
            else:
                usable += 1
                if _admit(selected, rank):
                    _insert(selected, rank, sources, _measure(curve, primary, shift))
        if cancel:
            cancel()
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        checks = field.finish(cancel)
    rows = [r for _, _, r in selected]
    bands = Counter(r["band"] for r in rows)
    shown = dict(sorted(bands.items(), key=lambda x: (-x[1], x[0]))[:32])
    sampled = sources > _SAMPLE_LIMIT
    metrics = (
        "primary_points",
        "primary_span_days",
        "median_error_ppm",
        "adjacent_pairs",
        "adjacent_spacing_minutes",
        "adjacent_scatter_ppm",
        "two_hour_bins",
        "two_hour_scatter_ppm",
    )
    return json_safe(
        {
            "version": 1,
            **({"exposure_checks": checks} if checks is not None else {}),
            "sources": sources,
            "measurements": measurements,
            "valid_measurements": valid_measurements,
            "valid_points": _summary(n for _, _, n in native),
            "usable_sources": usable,
            "excluded": dict(sorted(excluded.items())),
            "primary_bands": shown,
            "other_primary_band_sources": len(rows) - sum(shown.values()),
            **{name: _summary(r[name] for r in rows) for name in metrics},
            "window": _window(rows, sources - usable, usable - len(rows)),
            "sampling": {
                "method": "lowest_source_id_hash" if sampled else "all",
                "source_limit": _SAMPLE_LIMIT,
                "valid_points_sources": len(native),
                "metrics_sources": len(rows),
                "omitted_sources": sources - len(native),
                "omitted_usable_sources": usable - len(rows),
            },
            "assumptions": {
                "primary_band": "Most distinct valid direct-flux timestamps, with a positive median.",
                "ppm": "Parts per million of each source's median direct flux in its primary band.",
                "min_primary_points": _MIN_PRIMARY,
                "min_adjacent_pairs": _MIN_PAIRS,
                "min_two_hour_bins": _MIN_BINS,
                "adjacent_scatter_ppm": "Scaled MAD of adjacent differences within 30 minutes divided by sqrt(2).",
                "two_hour_scatter_ppm": "Scaled MAD across complete non-overlapping 2 h bin means.",
                "window": "Uniform orbital phases. Each 2 h event must be bracketed by valid midpoints with gaps at most 30 min.",
            },
            "limitations": [
                "Scatter includes stellar variability and systematic errors. Estimating depth sensitivity requires injection and recovery.",
                "Window fractions measure sampling only. They omit transit geometry, depth, detection efficiency and false alarms.",
                "Narrow windows can fall between sampled phases. Trials on the same source share observations.",
            ],
        }
    )
