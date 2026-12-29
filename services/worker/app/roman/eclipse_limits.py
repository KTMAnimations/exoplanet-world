"""Conditional eclipse sensitivity for a frozen periodic dimming signal.

This diagnostic does not search over phases or decide how to classify a source.
All model depths are fractional and positive for dimming. Times are in days.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np

from .models import LightCurve, json_safe
from .transit_data import (
    bright_excursions,
    normalize,
    red_factor,
    select_samples,
    signal_window,
)
from .transit_fit import SECONDS, trapezoid
from .transit_vetting import prediction

# Reference scales from transit_vetting. These are local precision comparisons.
_HALF_PHASE_SIGMA = 6.0
_PARITY_SIGMA = 3.5
_Z95 = NormalDist().inv_cdf(0.95)
_Z975 = NormalDist().inv_cdf(0.975)
_Z90 = NormalDist().inv_cdf(0.90)


@dataclass(frozen=True)
class _Event:
    depth: float
    error: float
    points: int
    baseline_points: int


def _blank(period, threshold, phase):
    return {
        "status": "unavailable",
        "reason": None,
        "period_days": period,
        "phase": phase,
        "depth": None,
        "depth_err": None,
        "snr": None,
        "event_count": 0,
        "events_in_span": 0,
        "events_sampled": 0,
        "effective_events": None,
        "scatter_factor": None,
        "points": 0,
        "baseline_points": 0,
        "upper_95": None,
        "upper_95_ppm": None,
        "upper_95_fraction_primary": None,
        "threshold_sigma": threshold,
        "above_threshold": None,
        "sensitivity_90": None,
        "sensitivity_90_ppm": None,
        "sensitivity_90_fraction_primary": None,
        "flags": [],
    }


def _measure(row, depth, error, primary, *, contrast=False):
    """Report a bound on a positive dip or on the absolute even-odd contrast."""
    if not math.isfinite(depth) or not math.isfinite(error) or error <= 0:
        row["reason"] = "The fitted uncertainty is not usable."
        return
    z = depth / error
    threshold = row["threshold_sigma"]
    row.update(
        depth=depth,
        depth_err=error,
        snr=z,
        above_threshold=(abs(z) if contrast else z) >= threshold,
    )
    if not contrast and z <= -threshold:
        row["reason"] = (
            "A significant brightening contradicts the isolated dip model. "
            "Check variability and the local baseline before interpreting this phase."
        )
        return
    # For a signed difference, take the largest absolute endpoint of the
    # two-sided interval. A negative dip cannot force an arbitrarily tight bound.
    upper = abs(depth) + _Z975 * error if contrast else max(depth, 0.0) + _Z95 * error
    # At least 90% Gaussian power for either direction of the parity contrast.
    sensitivity = (threshold + _Z90) * error
    row.update(
        status="measured",
        upper_95=upper,
        upper_95_ppm=upper * 1e6,
        upper_95_fraction_primary=upper / primary,
        sensitivity_90=sensitivity,
        sensitivity_90_ppm=sensitivity * 1e6,
        sensitivity_90_fraction_primary=sensitivity / primary,
    )


def _fit_event(x, y, error, profile, baseline):
    """Fit a local intercept, slope and exposure-integrated blocked flux.

    Centering and scaling the design on the contact duration keeps the fit
    well conditioned. Include covariance with the intercept in the depth error.
    """
    inside = profile >= 0.05
    if (
        inside.sum() < 2
        or (baseline & (x < 0)).sum() < 2
        or (baseline & (x > 0)).sum() < 2
    ):
        return None
    keep = inside | baseline
    a = np.column_stack((np.ones(keep.sum()), x[keep], -profile[keep]))
    a /= error[keep, None]
    try:
        u, singular, vt = np.linalg.svd(a, full_matrices=False)
    except np.linalg.LinAlgError:
        return None
    if singular[-1] <= 1e-9 * singular[0]:
        return None
    inv = vt.T / singular
    target = y[keep] / error[keep]
    coeff = inv @ (u.T @ target)
    level, _, blocked = coeff
    if level <= 3 * np.linalg.norm(inv[0]):
        return None
    depth = blocked / level
    # The local residual floor also accounts for mismatch with the assumed
    # contact shape. The duration-bin red-noise factor is applied separately.
    scale = max(1.0, np.linalg.norm(target - a @ coeff) / math.sqrt(len(target) - 3))
    uncertainty = scale * np.linalg.norm(inv[2] - depth * inv[0]) / level
    if not (math.isfinite(depth) and math.isfinite(uncertainty) and uncertainty > 0):
        return None
    return _Event(
        float(depth), float(uncertainty), int(inside.sum()), int(baseline.sum())
    )


def _summarize(row, events, beta, primary):
    row.update(
        event_count=len(events),
        points=sum(ev.points for ev in events),
        baseline_points=sum(ev.baseline_points for ev in events),
    )
    if not events:
        row["reason"] = (
            "No samples cover this eclipse phase."
            if not row["events_sampled"]
            else "No sampled eclipse has a usable shape and a local baseline on both sides."
        )
        return
    if row["events_in_span"] > len(events):
        row["flags"].append("Some expected eclipses lack local coverage.")
    if beta is None:
        row["reason"] = (
            "Too few populated baseline bins to measure duration-scale noise."
        )
        return
    errors = np.array([ev.error for ev in events])
    depths = np.array([ev.depth for ev in events])
    weights = (errors.min() / errors) ** 2
    weights /= weights.sum()
    depth = float(weights @ depths)
    scatter = 1.0
    if len(events) > 1:
        scatter = max(
            1.0, np.linalg.norm((depths - depth) / errors) / math.sqrt(len(events) - 1)
        )
    else:
        row["flags"].append("Only one eclipse window was usable.")
    if scatter > 1.5 * beta:
        row["flags"].append("Depth scatter exceeds the duration-scale noise estimate.")
    row["effective_events"] = 1.0 / float(weights @ weights)
    row["scatter_factor"] = float(scatter)
    if len(events) > 1 and row["effective_events"] < 1.5:
        row["flags"].append("Most of the precision comes from one eclipse.")
    # Use the larger floor rather than treating two estimates of the same
    # correlated fluctuations as independent noise sources.
    sigma = float(np.linalg.norm(weights * errors) * max(beta, scatter))
    _measure(row, depth, sigma, primary)


def _parity(row, even, odd, primary):
    for key in (
        "event_count",
        "events_in_span",
        "events_sampled",
        "points",
        "baseline_points",
    ):
        row[key] = even[key] + odd[key]
    row["flags"] = [
        f"{name} series. {flag}"
        for name, arm in (("Even", even), ("Odd", odd))
        for flag in arm["flags"]
    ]
    for name, arm in (("even", even), ("odd", odd)):
        if arm["status"] != "measured":
            row["reason"] = (
                f"Cannot compare parities. The {name} series is unavailable. {arm['reason']}"
            )
            return
    _measure(
        row,
        even["depth"] - odd["depth"],
        math.hypot(even["depth_err"], odd["depth_err"]),
        primary,
        contrast=True,
    )


def _fit_windows(s, signal, result, cutoff):
    epoch, period = result["epoch"], result["period_days"]
    duration = result["duration_hours"] / 24.0
    primary = result["primary_depth"]
    # Number every *half* cycle, so phase 0.5 and both parities of phase 0
    # occupy disjoint windows. Never enumerate every cycle through long gaps.
    half = period / 2
    number = np.rint((s.time - epoch) / half).astype(np.int64)
    offset = s.time - epoch - number * half
    x = offset / duration
    outside = np.abs(offset) > 0.65 * duration + s.exposure / 2
    y, e, _, info = normalize(
        s,
        ~outside,
        half_width=max(signal.get("trend_half_width_days") or 0.55, 2.2 * duration),
    )
    factor, bins = red_factor(s.time, y, e, outside, duration)
    beta = factor if bins >= 8 else None
    result.update(
        red_noise_factor=beta, red_noise_bins=bins, error_scale=info["error_scale"]
    )
    if beta is None:
        result["flags"].append(
            "Insufficient duration-scale noise coverage for quantitative limits."
        )
    elif beta > 1.5:
        result["flags"].append(
            "Correlated noise inflates the conditional depth errors."
        )
    profile = trapezoid(
        s.time, s.exposure, epoch, half, duration, result["ingress_fraction"]
    )
    local = outside & (np.abs(x) <= 2.0)
    groups = {"secondary": [], "even": [], "odd": []}
    first = float(np.min(s.time - s.exposure / 2))
    last = float(np.max(s.time + s.exposure / 2))
    for key in groups:
        row = result[key]
        p = row["period_days"]
        origin = epoch + row["phase"] * p
        low, high = math.ceil((first - origin) / p), math.floor((last - origin) / p)
        row["events_in_span"] = max(0, high - low + 1)
    edges = np.r_[0, np.flatnonzero(np.diff(number)) + 1, len(number)]
    sampled = np.maximum.reduceat(profile, edges[:-1]) >= 0.05
    for start, end in zip(edges[:-1][sampled], edges[1:][sampled]):
        k = int(number[start])
        center = epoch + k * half
        if center < first or center > last:
            continue
        if cutoff is not None and center - 0.5 * duration <= cutoff:
            continue
        key = "secondary" if k % 2 else ("odd" if k % 4 else "even")
        sl = slice(start, end)
        row = result[key]
        row["events_sampled"] += 1
        ev = _fit_event(x[sl], y[sl], e[sl], profile[sl], local[sl])
        if ev is not None:
            groups[key].append(ev)
    for key, events in groups.items():
        _summarize(result[key], events, beta, primary)
    _parity(result["odd_even"], result["even"], result["odd"], primary)
    # Endpoints bound a quadratic timing variance with positive semidefinite covariance.
    cycles = [(first - epoch) / period, (last - epoch) / period]
    try:
        errors = [prediction(signal, k)["epoch_err_days"] for k in cycles]
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, OverflowError):
        # An incomplete timing covariance does not change the frozen centers.
        errors = []
    if errors and all(v is not None for v in errors):
        result["timing_3sigma_hours"] = 72 * max(errors)
        if result["timing_3sigma_hours"] >= result["duration_hours"] / 2:
            result["flags"].append(
                "Timing uncertainty spans at least half an eclipse. Limits apply only at the fixed centers."
            )
    else:
        result["flags"].append(
            "Timing uncertainty is unavailable. Limits apply only at the fixed centers."
        )


def eclipse_limits(curve: LightCurve, signal: dict, *, later: bool = False) -> dict:
    """Measure circular phase-0.5 depth and signed even-minus-odd depth at 2P.

    Pass a separate subsequent curve and later=True to use only measurements
    strictly beyond the original baseline. The supplied ephemeris is never fit.
    """
    result = {
        "status": "unavailable",
        "scope": "later" if later else "observed",
        "reason": None,
        "source_id": curve.source_id,
        "time_system": curve.time_system,
        "band": None,
        "period_days": None,
        "epoch": None,
        "primary_depth": None,
        "duration_hours": None,
        "ingress_fraction": None,
        "red_noise_factor": None,
        "red_noise_bins": 0,
        "error_scale": None,
        "usable": 0,
        "excluded_points": 0,
        "repeated_times": 0,
        "timing_3sigma_hours": None,
        "flags": [],
        "secondary": _blank(None, _HALF_PHASE_SIGMA, 0.5),
        "even": _blank(None, _HALF_PHASE_SIGMA, 0.0),
        "odd": _blank(None, _HALF_PHASE_SIGMA, 0.5),
        "odd_even": _blank(None, _PARITY_SIGMA, None),
    }

    def unavailable(reason):
        result["reason"] = reason
        for key in ("secondary", "odd_even", "even", "odd"):
            row = result[key]
            result[key] = _blank(
                row["period_days"], row["threshold_sigma"], row["phase"]
            )
            result[key]["reason"] = reason
        return json_safe(result)

    if not isinstance(signal, dict) or signal.get("kind") != "transit":
        return unavailable("A periodic transit signal is required.")
    if (
        signal.get("source_id") != curve.source_id
        or signal.get("time_system") != curve.time_system
    ):
        return unavailable("Use observations of the same source and time system.")
    band = signal.get("band")
    if not isinstance(band, str) or not band:
        return unavailable("A detection filter is required.")
    result["band"] = band
    if curve.flux_kind == "difference" and curve.reference_flux is None:
        return unavailable(
            "A measured reference flux is required for difference photometry."
        )
    try:
        epoch, period, depth, hours = (
            float(signal[k])
            for k in ("epoch", "period_days", "depth", "duration_hours")
        )
        if (
            not all(map(math.isfinite, (epoch, period, depth, hours)))
            or depth <= 0
            or period <= 0
            or not 0 < hours < 12 * period
        ):
            return unavailable(
                "A finite period, positive depth and disjoint eclipse windows are required."
            )
        result.update(
            epoch=epoch, period_days=period, primary_depth=depth, duration_hours=hours
        )
        for name in ("secondary", "even", "odd", "odd_even"):
            result[name]["period_days"] = period if name == "secondary" else 2 * period
        fits = signal.get("fits", {})
        if not isinstance(fits, dict) or not isinstance(
            fits.get("trapezoid", {}), dict
        ):
            return unavailable("The fitted contact shape is invalid.")
        shape = fits.get("trapezoid", {})
        ingress = shape.get("ingress_fraction")
        if ingress is None:
            ingress = 0.06
            result["flags"].append(
                "An ingress fraction of 0.06 is assumed because the contacts were unresolved."
            )
        if not 0 < float(ingress) <= 0.5:
            return unavailable("The contact shape is invalid.")
        result["ingress_fraction"] = float(ingress)
        cutoff = None
        if later and signal.get("baseline_end") is None:
            return unavailable("The original observation cutoff is unavailable.")
        if signal.get("baseline_end") is not None:
            end = float(signal["baseline_end"])
            if not math.isfinite(end):
                return unavailable("The original observation cutoff is unavailable.")
            # Split before deduplication. A lower-error duplicate straddling
            # the cutoff must not replace an independent, shorter exposure.
            half_exposure = curve.exposure_s / SECONDS / 2
            if later:
                cutoff = end
                within = curve.time - half_exposure > end
            else:
                within = curve.time + half_exposure <= end
            if not within.all():
                curve = curve.subset(within)
        s, audit = select_samples(curve, band, strict=True)
        if not len(s.time):
            return unavailable(
                "No valid measurements in the requested filter and time window."
            )
        excluded = s.exposure + hours / 24 >= period / 2
        for window in signal.get("previous_windows", []):
            if not isinstance(window, dict):
                return unavailable("An earlier signal window is invalid.")
            excluded |= signal_window(s, window)
        if signal.get("excluded_bright_points") and not later:
            excluded |= bright_excursions(s)
        s = s.subset(~excluded)
        result.update(
            usable=len(s.time),
            excluded_points=int(excluded.sum()),
            repeated_times=audit["repeated_times"],
        )
        if not len(s.time):
            return unavailable(
                "No usable exposures remain outside earlier signals or overlapping windows."
            )
        if np.max(abs(s.time - epoch)) / period > 1e12:
            return unavailable(
                "The cycle count is too large to assign parity reliably."
            )
        _fit_windows(s, signal, result, cutoff)
    except (
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
        FloatingPointError,
        ZeroDivisionError,
    ):
        return unavailable(
            "The ephemeris, reference flux or out-of-eclipse baseline is unavailable."
        )
    count = sum(
        result[key]["status"] == "measured" for key in ("secondary", "odd_even")
    )
    if count == 2:
        result["status"] = "measured"
    else:
        result["status"] = "partial" if count else "unavailable"
        result["reason"] = " ".join(
            result[key]["reason"] or "" for key in ("secondary", "odd_even")
        ).strip()
    result["flags"].append(
        "Equal-depth eclipses can repeat at half the orbital period. Other phases and shapes remain untested."
    )
    return json_safe(result)
