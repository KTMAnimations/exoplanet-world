"""Bounded duration-aware period scan and aperiodic dip search."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from astropy.timeseries import BoxLeastSquares

from .transit_data import depth_summary, event_depths, red_factor, sums
from .transit_fit import phase_time


@dataclass(frozen=True)
class Peak:
    epoch: float
    period: float | None
    duration: float
    depth: float
    score: float
    scan_factor: float = 1.0


# Bounds on the search domain, not host-star priors. Resolve shorter events at
# short periods and permit longer contacts at lower orbital frequencies.
_BANDS = (
    (0.5, 0.4),
    (1.0, 0.5),
    (2.0, 0.5),
    (4.0, 0.75),
    (10.0, 1.0),
    (35.0, 1.5),
    (120.0, 2.0),
    (np.inf, 3.0),
)
_DURATIONS = np.array(
    [0.4, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0]
)


def grid_plan(t, config):
    span = np.ptp(t)
    end = min(config.max_period_days, span)
    start = config.min_period_days
    plan = []
    if span <= start:
        return plan
    for cap, min_hours in _BANDS:
        stop = min(end, cap)
        if stop <= start:
            continue
        max_hours = min(
            start * 24.0 * 0.20, 6.0 * start ** (1.0 / 3.0), config.max_duration_hours
        )
        widths = _DURATIONS[
            (_DURATIONS >= min(min_hours, max_hours)) & (_DURATIONS <= max_hours)
        ]
        if not len(widths):
            widths = np.array([max_hours])
        # Maximum drift of the nearest grid point in one full baseline is
        # approximately half a frequency step times the shortest trial duration.
        n = 1 + max(
            1,
            int(
                np.ceil(
                    np.log(stop / start) * span * 24.0 / (config.grid_step * widths[0])
                )
            ),
        )
        plan.append(
            {
                "min_period_days": start,
                "max_period_days": stop,
                "duration_hours": widths.tolist(),
                "periods": n,
            }
        )
        start = stop
    return plan


def _scan_series(y, e, threshold):
    # A single very bad pixel should not dominate the global box search.
    # The subsequent shape fits and all reported depths use measured fluxes.
    level = np.median(y)
    limit = max(12.0, 0.75 * threshold) * e
    clipped = np.clip(y - level, -limit, limit)
    return clipped + level


def _peak(power, i, origin):
    return Peak(
        origin + float(power.transit_time[i]),
        float(power.period[i]),
        float(power.duration[i]),
        float(power.depth[i]),
        float(power.power[i]),
    )


def _independent(events, limit):
    if len(events) < 2:
        return False
    # Require support from observations outside the strongest crossing. This
    # allows individually weak transits to build up coherently over many orbits.
    strongest = max(range(len(events)), key=lambda i: events[i]["snr"])
    return depth_summary(events[:strongest] + events[strongest + 1 :])["snr"] >= limit


def supported(events, threshold):
    if not _independent(events, max(3.0, 0.43 * threshold)):
        return False
    # A common repeated depth must improve on a single freely placed dip.
    # Otherwise a real isolated event plus noise can acquire an arbitrary period.
    score = depth_summary(events)["snr"]
    strongest = max(item["snr"] for item in events)
    if score**2 - strongest**2 < 9.0:
        return False
    # Guard against a few extreme single-point defects aliased into one period.
    rest = sum(item["snr_without_deepest_point"] for item in events)
    total = sum(item["snr"] for item in events)
    # Recurrent single-exposure dropouts can produce apparently spectacular
    # periodograms. Test high-significance crossings separately, since removing
    # the deepest point in many weak events is biased by selection.
    strong = [event for event in events if event["snr"] >= 5.0]
    if strong:
        high = sum(event["snr"] for event in strong)
        remaining = sum(event["snr_without_deepest_point"] for event in strong)
        if high > 0.5 * total and remaining < 0.18 * high:
            return False
    return (len(events) > 5 or rest >= 0.18 * total) and total > 0.0


def periodic_peaks(t, y, e, exp, plan, config, *, audit=None):
    if not plan:
        return
    if audit is not None:
        audit.update(
            {
                "best_coarse_snr": None,
                "local_peaks": 0,
                "retained_peaks": 0,
                "failed_independent_support": 0,
                "fine_scans": 0,
                "best_corrected_snr_checked": None,
                "failed_corrected_threshold": 0,
            }
        )
    scan = _scan_series(y, e, config.min_snr)
    bls = BoxLeastSquares(t - t[0], scan, dy=e)
    options = []
    for segment in plan:
        periods = np.geomspace(
            segment["min_period_days"], segment["max_period_days"], segment["periods"]
        )
        durations = np.array(segment["duration_hours"]) / 24.0
        result = bls.power(
            periods, durations, objective="snr", method="fast", oversample=3
        )
        power = np.asarray(result.power)
        peaks = np.flatnonzero(
            np.isfinite(power)
            & (power >= 0.78 * config.min_snr)
            & (power >= np.r_[-np.inf, power[:-1]])
            & (power >= np.r_[power[1:], -np.inf])
        )
        if audit is not None:
            finite = power[np.isfinite(power)]
            if finite.size:
                audit["best_coarse_snr"] = max(
                    float(finite.max()), audit["best_coarse_snr"] or 0.0
                )
            audit["local_peaks"] += len(peaks)
            audit["retained_peaks"] += min(len(peaks), 12)
        for i in peaks[np.argsort(power[peaks])[::-1][:12]]:
            options.append(_peak(result, i, t[0]))
    seen = []
    for rough in sorted(options, key=lambda a: a.score, reverse=True):
        width = rough.period * rough.duration / np.ptp(t)
        if any(abs(p - rough.period) < 0.6 * width for p in seen):
            continue
        seen.append(rough.period)
        events, _, _ = event_depths(
            t, scan, e, exp, rough.epoch, rough.period, rough.duration, 1.0
        )
        if (
            not _independent(events, 2.0)
            or max(ev["snr"] for ev in events) > 1.2 * rough.score
        ):
            if audit is not None:
                audit["failed_independent_support"] += 1
            continue
        # Resolve timing below the broad BLS phase bin before fitting contacts.
        low = max(config.min_period_days, rough.period - 0.58 * width)
        high = min(np.ptp(t), config.max_period_days, rough.period + 0.58 * width)
        widths = rough.duration * np.linspace(0.65, 1.35, 8)
        widths = widths[
            (widths < 0.25 * low) & (widths <= config.max_duration_hours / 24.0)
        ]
        if not len(widths) or high <= low:
            continue
        power = bls.power(
            np.linspace(low, high, 17), widths, objective="snr", oversample=10
        )
        if audit is not None:
            audit["fine_scans"] += 1
        i = np.argmax(power.power)
        if np.isfinite(power.power[i]) and power.power[i] >= 0.84 * config.min_snr:
            peak = _peak(power, i, t[0])
            outside = abs(phase_time(t, peak.epoch, peak.period)) > 0.7 * peak.duration
            beta, _ = red_factor(t, y, e, outside, peak.duration)
            if audit is not None:
                audit["best_corrected_snr_checked"] = max(
                    audit["best_corrected_snr_checked"] or 0.0, peak.score / beta
                )
                if peak.score < config.min_snr * beta:
                    audit["failed_corrected_threshold"] += 1
            # Do not promote an artifact created by masking a noise trough
            # during the subsequent transit-protected baseline refit.
            if peak.score >= config.min_snr * beta:
                yield Peak(
                    peak.epoch, peak.period, peak.duration, peak.depth, peak.score, beta
                )


def single_peaks(t, y, e, config):
    """All left-edge box windows, with local shoulders on both sides."""
    n = len(t)
    index = np.arange(n)
    candidates = []
    w = (np.median(e) / e) ** 2
    value = w * (1.0 - _scan_series(y, e, config.single_min_snr))
    for duration in _DURATIONS[_DURATIONS <= config.max_duration_hours] / 24.0:
        end = np.searchsorted(t, t + duration, side="left")
        before = np.searchsorted(t, t - 1.6 * duration)
        after = np.searchsorted(t, t + 2.6 * duration, side="right")
        valid = (end - index >= 3) & (index - before >= 2) & (after - end >= 2)
        # A large gap within a trial box can mimic a long event.
        valid &= (t[end - 1] - t) >= 0.33 * duration
        if not valid.any():
            continue
        lo, hi, prev, nxt = index[valid], end[valid], before[valid], after[valid]
        wi = sums(w, lo, hi)
        wo = sums(w, prev, lo) + sums(w, hi, nxt)
        d = (
            sums(value, lo, hi) / wi
            - (sums(value, prev, lo) + sums(value, hi, nxt)) / wo
        )
        score = d / (np.median(e) * np.sqrt(1.0 / wi + 1.0 / wo))
        ii = np.flatnonzero(score >= 0.78 * config.single_min_snr)
        for i in ii[np.argsort(score[ii])[::-1][:16]]:
            center = 0.5 * (t[lo[i]] + t[hi[i] - 1])
            candidates.append(Peak(center, None, duration, d[i], score[i]))
    seen = []
    for peak in sorted(candidates, key=lambda a: a.score, reverse=True):
        if any(
            abs(peak.epoch - q.epoch) < 0.55 * max(peak.duration, q.duration)
            for q in seen
        ):
            continue
        seen.append(peak)
        yield peak


def isolated(t, y, e, peak, events, factor, threshold):
    if len(events) != 1 or events[0]["points"] < 3 or not events[0]["bracketed"]:
        return False
    if events[0]["snr_without_deepest_point"] < 0.53 * threshold:
        return False
    dt = phase_time(t, peak.epoch, None) / peak.duration
    inside = abs(dt) <= 0.42
    # Require a local return to baseline. This also rejects many steps and
    # prevents a low isolated visit between long observing gaps becoming a dip.
    wi = 1.0 / e[inside] ** 2
    for mask in ((dt < -0.65) & (dt > -2.2), (dt > 0.65) & (dt < 2.2)):
        if mask.sum() < 2:
            return False
        wo = 1.0 / e[mask] ** 2
        local_depth = np.average(y[mask], weights=wo) - np.average(
            y[inside], weights=wi
        )
        if local_depth < 0.45 * threshold * factor * np.sqrt(
            1.0 / wo.sum() + 1.0 / wi.sum()
        ):
            return False
    return True
