"""Search a Roman light curve for periodic and isolated dimming signals."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import chain
from typing import NamedTuple

import numpy as np

from .models import LightCurve, json_safe
from .transit_calibration import permutation_test, sample_digest
from .transit_data import (
    bright_excursions,
    depth_summary,
    event_depths,
    normalize,
    red_factor,
    select_samples,
    signal_window,
    transit_series,
)
from .transit_fit import (
    fit_shape,
    phase_time,
    physical_fit,
    single_baseline,
    timing_grid,
)
from .transit_search import (
    Peak,
    grid_plan,
    isolated,
    periodic_peaks,
    single_peaks,
    supported,
)
from .transit_vetting import compare_periodic_variation, prediction, vet


__all__ = [
    "TransitConfig",
    "search_transits",
    "transit_series",
    "check_predictions",
    "refine_transit",
    "calibrate_transit",
]


@dataclass(frozen=True)
class TransitConfig:
    """Period and exposure clocks are in days and seconds, respectively."""

    min_period_days: float = 0.5
    max_period_days: float = 10.0
    min_snr: float = 7.0
    max_signals: int = 3
    single_dips: bool = True
    single_min_snr: float = 8.0
    physical_fit: bool = True
    preferred_band: str = "F146"
    limb_darkening: tuple[float, float] = (0.25, 0.2)
    trend_half_width_days: float = 0.55
    max_duration_hours: float = 12.0
    grid_step: float = 0.55
    max_trial_periods: int = 60000
    max_trial_samples: int = 350_000_000
    max_candidates: int = 12
    refine_timing: bool = True

    def __post_init__(self):
        for value in (
            self.min_period_days,
            self.max_period_days,
            self.min_snr,
            self.single_min_snr,
            self.trend_half_width_days,
            self.max_duration_hours,
            self.grid_step,
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError("Supply finite numeric transit search settings.")
        if any(
            type(x) is not bool
            for x in (self.physical_fit, self.single_dips, self.refine_timing)
        ):
            raise ValueError(
                "The physical_fit, single_dips and refine_timing switches must be Boolean."
            )
        if not 0.1 <= self.min_period_days < self.max_period_days <= 10000.0:
            raise ValueError(
                "Require ordered period bounds between 0.1 and 10,000 days."
            )
        if not (0.0 < self.min_snr <= 10000.0 and 0.0 < self.single_min_snr <= 10000.0):
            raise ValueError(
                "Transit detection thresholds must be finite and positive."
            )
        if (
            not 0.05 <= self.grid_step <= 1.0
            or not 0.4 <= self.max_duration_hours <= 12.0
        ):
            raise ValueError("Invalid grid spacing or maximum duration.")
        if not 0.25 <= self.trend_half_width_days <= 20.0:
            raise ValueError("Invalid detrending window.")
        for count in (
            self.max_signals,
            self.max_candidates,
            self.max_trial_periods,
            self.max_trial_samples,
        ):
            if not isinstance(count, int) or isinstance(count, bool) or count < 1:
                raise ValueError("Transit search budgets must be positive integers.")
        if (
            not isinstance(self.preferred_band, str)
            or not self.preferred_band.strip()
            or len(self.preferred_band) > 64
        ):
            raise ValueError("Specify a preferred band for the transit search.")
        if (
            not isinstance(self.limb_darkening, (tuple, list))
            or len(self.limb_darkening) != 2
            or any(
                type(x) not in (int, float) or not math.isfinite(x)
                for x in self.limb_darkening
            )
        ):
            raise ValueError("Supply two finite quadratic limb-darkening coefficients.")
        object.__setattr__(self, "limb_darkening", tuple(self.limb_darkening))
        a, b = self.limb_darkening
        if not (a >= 0.0 and a + 2.0 * b >= 0.0 and a + b < 1.0):
            raise ValueError("Quadratic limb darkening must be positive and monotonic.")


def _mask(s, peak):
    offset = phase_time(s.time, peak.epoch, peak.period)
    return abs(offset) <= 0.72 * peak.duration + 0.5 * s.exposure


class _Crossings(NamedTuple):
    y: np.ndarray
    e: np.ndarray
    trend: np.ndarray
    factor: float
    bins: int
    events: list[dict]
    inside: np.ndarray
    outside: np.ndarray


def _measure_crossings(s, prior_mask, peak, width, shape):
    t, exp = s.time[~prior_mask], s.exposure[~prior_mask]
    excluded = _mask(s, peak)
    y, e, trend, _ = normalize(s, prior_mask | excluded, half_width=width)
    y, e = y[~prior_mask], e[~prior_mask]
    factor, bins = red_factor(t, y, e, ~excluded[~prior_mask], peak.duration)
    events, inside, outside = event_depths(
        t,
        y,
        e,
        exp,
        peak.epoch,
        peak.period,
        peak.duration,
        factor,
        shape.get("ingress_fraction"),
    )
    return _Crossings(y, e, trend, factor, bins, events, inside, outside)


def _timing_uncertainty(s, mask, peak, width, shape, measurement, config):
    """Estimate local timing spread without moving the original ephemeris."""
    t, exp = s.time[~mask], s.exposure[~mask]
    summary = depth_summary(measurement.events)
    limits = (config.min_period_days, config.max_period_days)
    maximum = config.max_duration_hours / 24.0
    # If a joint fit failed, keep the box's equivalent width as a starting
    # point. The grid still tests the same set of trapezoids.
    reference = (
        shape
        if shape["status"] == "fitted"
        else {
            "epoch": peak.epoch,
            "period_days": peak.period,
            "duration_hours": 24.0 * peak.duration / 0.94,
            "ingress_fraction": 0.06,
            "depth": summary["depth"],
            "baseline": 1.0,
        }
    )
    timing = timing_grid(
        t,
        measurement.y,
        measurement.e,
        exp,
        reference,
        measurement.factor,
        limits,
        maximum,
    )
    timing.update(
        {
            "adopted": False,
            "reference_fit_status": shape["status"],
            "reference_event_count": len(measurement.events),
            "reference_snr": summary["snr"],
        }
    )
    if timing["status"] != "measured":
        return timing
    if shape.get("epoch_err_days") and shape.get("period_err_days"):
        timing["reason"] = "The joint contact fit already resolves the timing."
        return timing
    # Preserve the detection ephemeris exactly. The second moment about the
    # reported times includes any offset from the grid's mean, so uncertainty
    # cannot shrink simply because a neighboring model prefers other times.
    delta = np.array(
        [timing["epoch"] - peak.epoch, timing["period_days"] - peak.period]
    )
    second_moment = np.asarray(timing["timing_cov_days2"]) + np.outer(delta, delta)
    timing["timing_second_moment_days2"] = second_moment.tolist()
    timing["adopted"] = True
    return timing


def _evaluate(
    curve, s, prior_mask, previous, peak, config, baseline_end, unmasked, rejections
):
    def reject(reason):
        rejections[reason] = rejections.get(reason, 0) + 1
        return None

    t, exp = s.time[~prior_mask], s.exposure[~prior_mask]
    width = max(config.trend_half_width_days, 2.2 * peak.duration)
    y, e, _, _ = normalize(s, prior_mask | _mask(s, peak), half_width=width)
    y, e = y[~prior_mask], e[~prior_mask]
    outside = ~_mask(s, peak)[~prior_mask]
    factor, _ = red_factor(t, y, e, outside, peak.duration)
    threshold = config.min_snr if peak.period else config.single_min_snr
    events, _, _ = event_depths(
        t, y, e, exp, peak.epoch, peak.period, peak.duration, factor
    )
    if not events or (depth_summary(events)["snr"] or 0.0) < 0.68 * threshold:
        return reject("insufficient_initial_depth")
    if peak.period:
        if len(events) < 2:
            return reject("insufficient_events")
        # Anchor the epoch to a covered crossing, even when the first visits
        # have an extended gap from the rest of the series.
        peak = replace(peak, epoch=events[0]["epoch"])
    else:
        if events[0]["snr_without_deepest_point"] < 0.4 * threshold:
            return reject("single_point")
    depth = depth_summary(events)["depth"]
    shape = fit_shape(
        t,
        y,
        e,
        exp,
        peak.epoch,
        peak.period,
        peak.duration,
        depth,
        factor,
        (config.min_period_days, config.max_period_days),
        config.max_duration_hours / 24.0,
    )
    if shape["status"] == "fitted":
        peak = Peak(
            shape["epoch"],
            shape["period_days"],
            shape["duration_hours"] / 24.0,
            shape["depth"],
            peak.score,
            peak.scan_factor,
        )
    measurement = _measure_crossings(s, prior_mask, peak, width, shape)
    events = measurement.events
    if not events:
        return reject("insufficient_fitted_coverage")
    summary = depth_summary(events)
    if summary["snr"] < threshold or summary["depth"] <= 0.0:
        return reject("insufficient_fitted_depth")
    local_test = None
    timing = None
    if peak.period:
        if not supported(events, threshold):
            return reject("event_coherence")
        if config.refine_timing and len(events) >= 3 and summary["snr"] < 20.0:
            timing = _timing_uncertainty(
                s, prior_mask, peak, width, shape, measurement, config
            )
    y, e, trend, factor, bins, events, inside, outside = measurement
    if not peak.period:
        if not isolated(t, y, e, peak, events, factor, threshold):
            return reject("single_event_support")
        local_test = single_baseline(
            t,
            s.raw[~prior_mask],
            e * trend[~prior_mask],
            exp,
            peak.epoch,
            peak.duration,
            shape.get("ingress_fraction", 0.06),
            factor,
        )
        if not local_test or local_test["snr"] < 0.75 * threshold:
            return reject("single_event_baseline")
    physical = {
        "status": "not_evaluated",
        "reason": "No period is available for a circular orbit.",
    }
    if peak.period:
        if config.physical_fit:
            physical = physical_fit(
                t,
                y,
                e,
                exp,
                peak.epoch,
                peak.period,
                peak.duration,
                shape.get("depth", summary["depth"]),
                factor,
                config.limb_darkening,
                curve.source.metadata,
            )
        else:
            physical["reason"] = "Physical fitting is disabled."
    signal = {
        "search_config": config,
        "scan_sha256": sample_digest(s, prior_mask),
        "kind": "transit" if peak.period else "single_dip",
        "source_id": curve.source_id,
        "time_system": curve.time_system,
        "period_days": peak.period,
        "epoch": peak.epoch,
        "duration_hours": peak.duration * 24.0,
        "epoch_err_days": shape.get("epoch_err_days"),
        "period_err_days": shape.get("period_err_days"),
        "duration_err_hours": shape.get("duration_err_hours"),
        "depth": shape.get("depth", summary["depth"]),
        "depth_err": shape.get("depth_err") or summary["depth_err"],
        "depth_method": "trapezoid" if shape.get("depth_err") else "event windows",
        "snr": summary["snr"],
        "scan_snr": peak.score,
        "scan_red_noise_factor": peak.scan_factor if peak.period else None,
        "band": s.band,
        "baseline_end": baseline_end,
        "event_count": len(events),
        "events": events,
        "fits": {"trapezoid": shape, "physical": physical},
        "predictions": [],
        "trend_half_width_days": width,
        "previous_windows": previous,
        "flags": [],
    }
    if timing is not None:
        signal["fits"]["timing_grid"] = timing
        if timing["adopted"]:
            moment = timing["timing_second_moment_days2"]
            signal["epoch_err_days"] = math.sqrt(moment[0][0])
            signal["period_err_days"] = math.sqrt(moment[1][1])
            signal["flags"].append(
                "Timing errors use a local shape grid around the original ephemeris."
            )
    if shape.get("depth_err") is None:
        signal["depth"] = summary["depth"]
        signal["flags"].append(
            "Contact-fit errors are unresolved. Depth and error use the measured event windows."
        )
    for prev in previous:
        if peak.period and prev["period_days"]:
            ratio = max(peak.period, prev["period_days"]) / min(
                peak.period, prev["period_days"]
            )
            if abs(ratio - round(ratio)) < 0.01:
                signal["flags"].append(
                    "A previous signal has a related period. Check for a secondary eclipse."
                )
                break
    vet(curve, signal, t, y, e, exp, events, inside, outside, factor, bins)
    if local_test:
        signal["vetting"]["single_baseline"] = local_test
    if peak.period:
        comparison = compare_periodic_variation(
            t, *unmasked, exp, signal, max(factor, peak.scan_factor)
        )
        signal["vetting"]["periodic_variation"] = comparison
        if comparison and comparison["delta_bic"] > 10.0:
            signal["flags"].append(
                "Smooth orbital harmonics fit the original detrended data better than a dip alone. Check stellar variability."
            )
    return signal


def search_transits(curve: LightCurve, *, config: TransitConfig | None = None) -> dict:
    """Search one band, then cross-check available colors at the measured ephemeris."""
    cfg = config or TransitConfig()
    signals = []
    diagnostics = {
        "source_id": curve.source_id,
        "time_system": curve.time_system,
        "mode": "blind",
        "config": cfg,
        "passes": [],
    }
    result = {"signals": signals, "diagnostics": diagnostics}
    try:
        s, selection = select_samples(curve, cfg.preferred_band)
    except ValueError as exc:
        diagnostics["reason"] = str(exc)
        return json_safe(result)
    diagnostics.update(selection)
    n = len(s.time)
    if n < 12:
        diagnostics["reason"] = (
            "At least 12 distinct usable measurements in one band are required."
        )
        return json_safe(result)
    span = np.ptp(s.time)
    if not np.isfinite(span) or span <= 0.0 or span > 1e6:
        diagnostics["reason"] = "Unsupported or invalid observation span."
        return json_safe(result)
    diagnostics.update(
        {
            "baseline_days": span,
            "median_spacing_minutes": 1440.0 * np.median(np.diff(s.time)),
        }
    )
    baseline_end = float(np.max(s.time + s.exposure * 0.5))
    bright = bright_excursions(s)
    diagnostics["excluded_bright_points"] = int(bright.sum())
    if bright.any():
        s = s.subset(~bright)
        n = len(s.time)
        if n < 12:
            diagnostics["reason"] = "Insufficient baseline outside the brightening."
            return json_safe(result)
    previous = []
    prior_mask = np.zeros(n, dtype=bool)
    for _ in range(cfg.max_signals):
        if (~prior_mask).sum() < 12:
            diagnostics["stopped"] = (
                "Insufficient unmasked measurements for another search."
            )
            break
        try:
            y, e, _, audit = normalize(
                s, prior_mask, half_width=cfg.trend_half_width_days
            )
        except ValueError as exc:
            diagnostics["reason"] = str(exc)
            break
        t = s.time[~prior_mask]
        y, e, exp = y[~prior_mask], e[~prior_mask], s.exposure[~prior_mask]
        grid = grid_plan(t, cfg)
        trials = sum(r["periods"] for r in grid)
        info = {
            "grid": grid,
            "trial_periods": trials,
            "measurements": len(t),
            "periodic_candidates": 0,
            "single_candidates": 0,
            "periodic_scan": {},
            "rejections": {},
            **audit,
        }
        diagnostics["passes"].append(info)
        if not grid:
            info["periodic_skipped"] = (
                "Observation span does not exceed the minimum trial period."
            )
        elif trials > cfg.max_trial_periods or trials * len(t) > cfg.max_trial_samples:
            info["periodic_skipped"] = (
                "Grid exceeds the configured computation budget. Narrow the period range or select one season."
            )
            grid = []
        periodic = periodic_peaks(t, y, e, exp, grid, cfg, audit=info["periodic_scan"])
        singles = single_peaks(t, y, e, cfg) if cfg.single_dips else ()
        found = None
        for peak in chain(periodic, singles):
            key = "periodic_candidates" if peak.period else "single_candidates"
            if info[key] >= cfg.max_candidates:
                info[key + "_truncated"] = True
                continue
            info[key] += 1
            try:
                found = _evaluate(
                    curve,
                    s,
                    prior_mask,
                    previous,
                    peak,
                    cfg,
                    baseline_end,
                    (y, e),
                    info["rejections"],
                )
            except ValueError as exc:
                info["last_candidate_error"] = str(exc)
                continue
            if found:
                break
        if not found:
            break
        found["excluded_bright_points"] = diagnostics["excluded_bright_points"]
        if bright.any():
            found["flags"].append(
                "Extreme brightening excluded from this search. Check the full light curve."
            )
        signals.append(found)
        previous = previous + [
            {key: found[key] for key in ("epoch", "period_days", "duration_hours")}
        ]
        prior_mask |= signal_window(s, found)
    if not signals and "reason" not in diagnostics:
        if diagnostics["passes"] and "periodic_skipped" in diagnostics["passes"][0]:
            diagnostics["reason"] = diagnostics["passes"][0]["periodic_skipped"]
        else:
            diagnostics["reason"] = (
                "No tested dip passed the configured significance and coverage checks."
            )
    return json_safe(result)


def _prior_error(curve, signal):
    if signal.get("source_id") != curve.source_id:
        return "The supplied source differs from the original signal."
    if signal.get("time_system") != curve.time_system:
        return "The time systems differ. Homogenize the clocks before follow-up."
    if signal.get("kind") != "transit" or not signal.get("period_days"):
        return "A measured period is required for a prediction test."
    if signal.get("band") not in curve.band:
        return "The original detection band is unavailable."
    return None


def check_predictions(curve: LightCurve, signal: dict) -> dict:
    """Evaluate old predictions strictly on new data without optimizing phase."""
    result = {
        "status": "not_evaluated",
        "source_id": curve.source_id,
        "time_system": curve.time_system,
        "event_count": 0,
        "events": [],
        "flags": [],
    }
    invalid = _prior_error(curve, signal)
    if invalid:
        return {**result, "reason": invalid}
    p, epoch = signal["period_days"], signal["epoch"]
    duration = signal["duration_hours"] / 24.0
    cutoff = signal["baseline_end"]
    result.update(
        {
            "period_days": p,
            "epoch": epoch,
            "baseline_end": cutoff,
            "band": signal["band"],
        }
    )
    try:
        s, _ = select_samples(curve, signal["band"], strict=True)
        new = s.time - s.exposure * 0.5 > cutoff
        result["new_points"] = int(new.sum())
        if new.sum() < 8:
            return {
                **result,
                "reason": "Insufficient new data after the original observation window.",
            }
        s = s.subset(new)
        # Carry the discovery pass's earlier masks forward at their frozen
        # ephemerides. An overlapping deeper event cannot count as independent
        # recurrence of this signal.
        prior_mask = np.zeros(len(s.time), bool)
        for previous in signal.get("previous_windows", []):
            prior_mask |= signal_window(s, previous)
        result["prior_masked_points"] = int(prior_mask.sum())
        s = s.subset(~prior_mask)
        mask = signal_window(s, signal)
        if mask.sum() < 2 or (~mask).sum() < 5:
            return {
                **result,
                "reason": "Predicted windows or local baseline are not covered.",
            }
        y, e, _, _ = normalize(
            s, mask, half_width=signal.get("trend_half_width_days", 1.0)
        )
    except ValueError as exc:
        return {**result, "reason": str(exc)}
    factor, bins = red_factor(s.time, y, e, ~mask, duration)
    ingress = signal.get("fits", {}).get("trapezoid", {}).get("ingress_fraction")
    events, _, _ = event_depths(
        s.time, y, e, s.exposure, epoch, p, duration, factor, ingress
    )
    measurements = []
    for event in events:
        window = prediction(signal, event["cycle"])
        if window["epoch"] - 0.5 * duration <= cutoff:
            continue
        dt = (s.time - window["epoch"]) / duration
        if (
            not event["bracketed"]
            or not np.any((dt < -0.7) & (dt > -4.0))
            or not np.any((dt > 0.7) & (dt < 4.0))
        ):
            continue
        measurements.append({**window, **event})
    if not measurements:
        return {
            **result,
            "reason": "No fresh predicted event is bracketed by measurements and local baseline.",
        }
    summary = depth_summary(measurements)
    original = signal.get("vetting", {}).get("event_depth") or signal
    contrast = (summary["depth"] - original["depth"]) / math.hypot(
        summary["depth_err"], original["depth_err"]
    )
    if bins < 8:
        result["flags"].append("Too few independent bins to assess correlated noise.")
    if any(
        not ev["timing_resolved"] or 3.0 * ev["epoch_err_days"] > 0.5 * duration
        for ev in measurements
    ):
        result["flags"].append(
            "Timing is uncertain. A fixed-window nondetection does not exclude recurrence."
        )
    if signal.get("event_count", 0) < 3:
        result["flags"].append(
            "The original period is based on fewer than three covered events."
        )
    if abs(contrast) > 3.0:
        result["flags"].append(
            "New and original event depths differ by more than three formal errors."
        )
    result.update(
        {
            "status": "measured",
            "event_count": len(measurements),
            "events": measurements,
            "red_noise_factor": factor if bins >= 8 else None,
            "contrast_sigma": contrast,
            **summary,
        }
    )
    return json_safe(result)


def refine_transit(
    curve: LightCurve,
    signal: dict,
    *,
    period_window_days: float | None = None,
    config: TransitConfig | None = None,
) -> dict:
    """Joint search on a supplied combined curve around a prior period, distinct from holdout."""
    invalid = _prior_error(curve, signal)
    if invalid:
        return {"signals": [], "diagnostics": {"mode": "targeted", "reason": invalid}}
    p = signal["period_days"]
    if period_window_days is None:
        period_window_days = min(
            0.05 * p,
            max(0.0005 * p, 5.0 * (signal.get("period_err_days") or 0.001 * p)),
        )
    if not 0.0 < period_window_days < p:
        raise ValueError(
            "The period half-window must be positive and shorter than the prior period."
        )
    cfg = replace(
        config or TransitConfig(),
        min_period_days=max(0.1, p - period_window_days),
        max_period_days=min(10000.0, p + period_window_days),
        max_signals=1,
        single_dips=False,
        preferred_band=signal["band"],
    )
    # Restrict refits to the prior band, even if another filter now has more points.
    result = search_transits(curve.subset(curve.band == signal["band"]), config=cfg)
    result["diagnostics"].update(
        {
            "mode": "targeted",
            "prior_period_days": p,
            "prior_epoch": signal["epoch"],
            "period_window_days": period_window_days,
        }
    )
    for item in result["signals"]:
        offset = phase_time(signal["epoch"], item["epoch"], item["period_days"])
        item["prior_epoch_offset_hours"] = float(24.0 * offset)
        if abs(offset) > signal["duration_hours"] / 48.0:
            item["flags"].append(
                "Refined ephemeris misses the prior epoch. Check phase and cycle count."
            )
    return result


def calibrate_transit(
    curve: LightCurve,
    signal: dict,
    *,
    trials: int = 99,
    seed: int = 1420,
    block_days: float | None = None,
    config: TransitConfig | None = None,
    cancel: Callable[[], None] | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict:
    """Estimate how often any scanned period beats a candidate under block shuffling.

    This is a conditional recurrence diagnostic. It cannot assess physical source
    confusion, survey-wide selection, discovery novelty, or the probability of a planet.
    """
    if type(trials) is not int or not 1 <= trials <= 10000:
        raise ValueError("Use 1 to 10,000 block permutations.")
    if type(seed) is not int or seed < 0:
        raise ValueError("Use a nonnegative integer random seed.")
    if block_days is not None and (
        type(block_days) not in (float, int) or not 1e-6 <= block_days <= 10000.0
    ):
        raise ValueError(
            "The calibration block must have a positive finite length in days."
        )
    invalid = _prior_error(curve, signal)
    if invalid:
        return {"status": "not_evaluated", "reason": invalid}
    stored = signal.get("search_config")
    if stored and config and json_safe(config) != json_safe(TransitConfig(**stored)):
        return {
            "status": "not_evaluated",
            "reason": "Calibration requires the original search configuration.",
        }
    cfg = TransitConfig(**stored) if stored else (config or TransitConfig())
    return permutation_test(
        curve, signal, cfg, trials, seed, block_days, cancel, progress
    )
