"""Local transit models. All optimizer clocks are offsets in days, not full JD.

These conditional fits describe the shape of a dimming signal. Neither is a
prior on the nature of the companion or on the identity of the eclipsed star.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.optimize import least_squares

SECONDS = 86400.0


def phase_time(time, epoch, period):
    offset = time - epoch
    return offset if period is None else offset - period * np.rint(offset / period)


def _primitive(x, ingress):
    # Integral from -infinity to x of a trapezoid on [0,1] with unit peak.
    x = np.clip(x, 0.0, 1.0)
    edge = np.minimum(x, 1.0 - x)
    integral = (
        edge - 0.5 * ingress + 0.5 / ingress * np.maximum(ingress - edge, 0.0) ** 2
    )
    return np.where(x > 0.5, 1.0 - ingress - integral, integral)


def trapezoid(time, exposure_days, epoch, period, duration, ingress):
    """Exposure-averaged blocked-light profile. Support is shorter than one orbit."""
    x = phase_time(time, epoch, period) / duration + 0.5
    width = exposure_days / duration
    return np.clip(
        (_primitive(x + width * 0.5, ingress) - _primitive(x - width * 0.5, ingress))
        / width,
        0.0,
        1.0,
    )


def _covariance(result, scale):
    # Avoid reporting a finite error on a flat direction of a barely resolved fit.
    _, s, vt = np.linalg.svd(result.jac, full_matrices=False)
    if len(s) < len(result.x) or s[-1] <= s[0] * 1e-9:
        return None
    inflation = max(
        1.0,
        scale,
        np.sqrt(result.fun @ result.fun / max(len(result.fun) - len(result.x), 1)),
    )
    return (vt.T * (inflation / s) ** 2) @ vt


def _uncertainty(cov, j, multiplier=1.0):
    if cov is None or cov[j, j] <= 0:
        return None
    return float(np.sqrt(cov[j, j]) * abs(multiplier))


def fit_shape(
    t, y, e, exp, epoch, period, duration, depth, red_noise, period_limits, max_duration
):
    """Fit the period, central crossing, contact duration, ingress, depth and level."""
    center_cycle = (
        int(np.rint((0.5 * (t[-1] + t[0]) - epoch) / period)) if period else 0
    )
    center = epoch + center_cycle * (period or 0.0)
    cycles = max(1.0, np.ptp(t) / period) if period else 1.0
    local = abs(phase_time(t, center, period)) < 2.5 * duration
    if local.sum() < 9:
        return {
            "status": "not_evaluated",
            "reason": "Insufficient samples near the crossing.",
        }
    tt, yy, ee, xx = t[local] - center, y[local], e[local], exp[local]
    # Optimize in units of the original width and depth, i.e. O(1) coordinates.
    step = duration / cycles
    p_min, p_max = period_limits
    d_max = min(2.1, 0.26 * period / duration) if period else 2.1
    d_max = min(d_max, max_duration / duration)
    x0 = [0.0, 1.1, 0.16, 1.0, 0.0]
    lower = [-0.55, 0.55, 0.015, 0.15, -0.8]
    upper = [0.55, d_max, 0.5, 2.5, 0.8]
    if period:
        lower.append(max(-0.85, (p_min - period) / step))
        upper.append(min(0.85, (p_max - period) / step))
        x0.append(0.0)
    if np.any(np.array(lower) >= np.array(upper)):
        return {
            "status": "not_evaluated",
            "reason": "Insufficient width in the requested fitting interval.",
        }

    def evaluate(x):
        profile = trapezoid(
            tt,
            xx,
            x[0] * duration,
            period + x[5] * step if period else None,
            x[1] * duration,
            x[2],
        )
        return (yy - 1.0 - depth * (x[4] - x[3] * profile)) / ee

    try:
        result = least_squares(
            evaluate,
            np.clip(x0, lower, upper),
            bounds=(lower, upper),
            method="trf",
            loss="soft_l1",
            f_scale=3.0,
            max_nfev=65,
        )
        if not result.success or not np.all(np.isfinite(result.x)):
            return {"status": "failed", "reason": "Contact fit did not converge."}
        x = result.x
        p_fit = period + x[5] * step if period else None
        origin = center + x[0] * duration - center_cycle * (p_fit or 0.0)
        cov = _covariance(result, red_noise)
        timing = None
        if cov is not None:
            transform = np.zeros((2, len(x)))
            transform[0, 0] = duration
            if period:
                transform[0, 5], transform[1, 5] = -center_cycle * step, step
            timing = transform @ cov @ transform.T
        return {
            "status": "fitted",
            "model": "exposure-integrated trapezoid",
            "period_days": p_fit,
            "epoch": origin,
            "duration_hours": x[1] * duration * 24.0,
            "depth": x[3] * depth,
            "baseline": 1.0 + x[4] * depth,
            "ingress_fraction": x[2],
            "chi2": float(result.fun @ result.fun),
            "dof": int(len(yy) - len(x)),
            "timing_cov_days2": timing.tolist() if timing is not None else None,
            "epoch_err_days": _uncertainty(timing, 0),
            "period_err_days": _uncertainty(timing, 1) if period else None,
            "duration_err_hours": _uncertainty(cov, 1, duration * 24.0),
            "depth_err": _uncertainty(cov, 3, depth),
            "bounds_active": bool(np.any(result.active_mask)),
        }
    except (ValueError, ArithmeticError, np.linalg.LinAlgError):
        return {"status": "failed", "reason": "Contact model is ill-conditioned."}


def _geometry(period, duration, ratio, impact):
    chord_sq = (1.0 + ratio) ** 2 - impact**2
    scaled_axis = math.sqrt(
        impact**2 + chord_sq / math.sin(math.pi * duration / period) ** 2
    )
    return scaled_axis, math.degrees(math.acos(impact / scaled_axis))


def physical_fit(
    t, y, e, exp, epoch, period, duration, depth, red_noise, limb_darkening, star
):
    """Circular transit at fixed ephemeris, integrated over each native exposure."""
    if not period or depth <= 0 or depth > 0.2 or duration / period > 0.23:
        return {
            "status": "not_evaluated",
            "reason": "The signal is outside the circular transit fit domain.",
        }
    near = np.abs(phase_time(t, epoch, period)) < 1.6 * duration
    if near.sum() < 12:
        return {
            "status": "not_evaluated",
            "reason": "Too few points near predicted events.",
        }
    try:
        import batman
    except ImportError:
        return {"status": "not_evaluated", "reason": "batman is unavailable."}
    offsets = phase_time(t[near], epoch, period)
    xx, yy, ee = exp[near], y[near], e[near]
    n = 5 if np.max(xx) < 0.1 * duration else 11
    nodes, weights = np.polynomial.legendre.leggauss(n)
    sample = (offsets[:, None] + 0.5 * xx[:, None] * nodes).ravel()
    params = batman.TransitParams()
    params.t0, params.per, params.w, params.ecc = 0.0, float(period), 90.0, 0.0
    params.limb_dark, params.u = "quadratic", list(limb_darkening)
    params.rp = float(math.sqrt(depth))
    params.a, params.inc = _geometry(period, duration, params.rp, 0.3)
    try:
        model = batman.TransitModel(params, sample, nthreads=1)

        def residual(x):
            params.rp = float(x[0])
            impact = x[1] * (1.0 + x[0])
            params.a, params.inc = _geometry(period, x[2] * duration, x[0], impact)
            light = model.light_curve(params).reshape(-1, n)
            return (yy - 0.5 * np.sum(light * weights, axis=1) - x[3] * depth) / ee

        hi = [0.5, 0.99, min(1.8, 0.27 * period / duration), 0.5]
        # Low and high-impact starting points help expose V-shaped alternatives.
        trials = [
            least_squares(
                residual,
                [math.sqrt(depth), b, 1.0, 0.0],
                bounds=([1e-5, 0.0, 0.6, -0.5], hi),
                loss="soft_l1",
                f_scale=3.0,
                max_nfev=45,
            )
            for b in (0.25, 0.83)
        ]
        valid = [r for r in trials if r.success and np.isfinite(r.cost)]
        if not valid:
            return {"status": "failed", "reason": "Physical fit did not converge."}
        best = min(valid, key=lambda r: r.cost)
        ratio, b_frac, d, level = best.x
        impact = b_frac * (1.0 + ratio)
        axis, inc = _geometry(period, d * duration, ratio, impact)
        cov = _covariance(best, red_noise)
        # Mean stellar density assuming a dark, negligible-mass companion on a circular orbit.
        density = (
            3.0 * math.pi * axis**3 / (6.67430e-11 * (period * SECONDS) ** 2) / 1000.0
        )
        radius = star.get("radius_solar")
        mass = star.get("mass_solar")
        if (
            not isinstance(radius, (int, float))
            or radius <= 0
            or not np.isfinite(radius)
        ):
            radius = None
        if not isinstance(mass, (int, float)) or mass <= 0 or not np.isfinite(mass):
            mass = None
        return {
            "status": "fitted",
            "model": "batman circular transit with fixed ephemeris",
            "radius_ratio": float(ratio),
            "radius_ratio_err": _uncertainty(cov, 0),
            "impact_parameter": float(impact),
            "scaled_axis": float(axis),
            "inclination_deg": float(inc),
            "duration_hours": float(24.0 * d * duration),
            "grazing": bool(impact > 1.0 - ratio),
            "baseline": float(1.0 + level * depth),
            "limb_darkening_quadratic": list(limb_darkening),
            "exposure_quadrature_order": n,
            "chi2": float(best.fun @ best.fun),
            "dof": int(len(yy) - 4),
            "bounds_active": bool(np.any(best.active_mask)),
            "density_circular_g_cm3": float(density),
            "stellar_density_g_cm3": float(1.4098 * mass / radius**3)
            if radius and mass
            else None,
            "companion_radius_earth": float(ratio * radius * 109.076)
            if radius
            else None,
            "assumptions": [
                "Fixed transit times and quadratic limb darkening",
                "No contaminating light",
                "Circular orbit and negligible companion mass",
                "Conditional local covariance",
            ],
        }
    except (ValueError, RuntimeError, ArithmeticError, np.linalg.LinAlgError):
        return {"status": "failed", "reason": "Physical model is ill-conditioned."}


def event_timing(t, y, e, exp, event, duration, ingress, factor):
    """Estimate O-C at fixed shape with a profiled local level and depth.

    This diagnostic uses the discovery data only. It never adjusts the search
    period, its predictions, or the observation windows of a held-out test.
    """
    unavailable = {"status": "not_evaluated"}
    if ingress is None or event["snr"] < 4.0 or not event["bracketed"]:
        return {
            **unavailable,
            "reason": "Weak or unbracketed event, or unresolved template.",
        }
    origin = event["epoch"]
    lo, hi = np.searchsorted(t, [origin - 1.4 * duration, origin + 1.4 * duration])
    dt = t[lo:hi] - origin
    if len(dt) < 8 or not (dt[0] < -0.66 * duration and dt[-1] > 0.66 * duration):
        return {**unavailable, "reason": "Insufficient local baseline."}
    w = 1.0 / (e[lo:hi] * factor) ** 2
    centered = np.average(y[lo:hi], weights=w) - y[lo:hi]

    def scores(offsets):
        q = trapezoid(dt, exp[lo:hi], offsets[:, None], None, duration, ingress)
        q -= np.sum(w * q, axis=1)[:, None] / w.sum()
        norm = np.sum(w * q * q, axis=1)
        projection = np.maximum(0.0, np.sum(w * centered * q, axis=1))
        return np.divide(projection**2, norm, out=np.zeros_like(norm), where=norm > 0.0)

    grid = np.linspace(-0.35, 0.35, 101) * duration
    s = scores(grid)
    i = int(s.argmax())
    if i == 0 or i == len(grid) - 1 or s[i] < 16.0:
        return {**unavailable, "reason": "Weak or displaced timing peak."}
    if min(s[i] - s[i - 1], s[i] - s[i + 1]) > 1.0:
        grid = np.linspace(grid[i - 1], grid[i + 1], 101)
        s = scores(grid)
        i = int(s.argmax())
    # Keep only single contiguous confidence intervals bracketed by the grid.
    region = np.flatnonzero(s >= s[i] - 1.0)
    a, b = region[0], region[-1]
    if a == 0 or b == len(grid) - 1 or np.any(np.diff(region) > 1):
        return {**unavailable, "reason": "Unresolved or multimodal timing interval."}
    low = np.interp(s[i] - 1.0, [s[a - 1], s[a]], [grid[a - 1], grid[a]])
    high = np.interp(s[i] - 1.0, [s[b + 1], s[b]], [grid[b + 1], grid[b]])
    return {
        "status": "measured",
        "epoch": origin + grid[i],
        "offset_minutes": 1440.0 * grid[i],
        "err_minus_minutes": 1440.0 * (grid[i] - low),
        "err_plus_minutes": 1440.0 * (high - grid[i]),
    }


def single_baseline(t, raw, err, exp, epoch, duration, ingress, red_noise):
    """Fit a dip against a curved baseline directly in the original flux."""
    dt = (t - epoch) / duration
    local = abs(dt) < 2.2
    if local.sum() < 9:
        return None
    level = np.median(raw[local])
    if level <= 0.0:
        return None
    x = dt[local]
    q = trapezoid(t[local], exp[local], epoch, None, duration, ingress)
    matrix = np.column_stack([np.ones_like(x), x, x * x, -q]) / err[local, None]
    try:
        fit, residual, rank, sv = np.linalg.lstsq(
            matrix, (raw[local] - level) / err[local], rcond=None
        )
        if rank < 4 or sv[-1] < 1e-7 * sv[0]:
            return None
        rms = np.sqrt(residual[0] / (local.sum() - 4))
        uncertainty = np.sqrt(np.linalg.inv(matrix.T @ matrix)[-1, -1]) * max(
            1.0, rms, red_noise
        )
        return {
            "model": "local quadratic baseline and fixed exposure-averaged dip",
            "snr": fit[-1] / uncertainty,
            "depth": fit[-1] / level,
            "depth_err": uncertainty / level,
            "measurements": int(local.sum()),
        }
    except np.linalg.LinAlgError:
        return None


def timing_grid(t, y, e, exp, shape, factor, limits, max_duration):
    """Average nearby crossing times over a small family of contact shapes.

    Weak ingress measurements can leave a local optimum on one side of a
    cadence gap. Conditional likelihood over neighboring ephemerides is less
    sensitive to that choice. Only evaluate the already detected alias.
    """
    period, epoch = shape["period_days"], shape["epoch"]
    duration = shape["duration_hours"] / 24.0
    width = duration * (1.0 - shape["ingress_fraction"])
    cycle = np.rint((t - epoch) / period)
    center = np.rint((cycle.min() + cycle.max()) * 0.5)
    offsets = t - epoch - period * cycle
    local = abs(offsets) < 1.75 * duration
    if not 20 <= local.sum() <= 1024 or np.ptp(cycle[local]) < 2:
        return {
            "status": "not_evaluated",
            "reason": "The local timing grid requires 20–1,024 nearby samples over three or more cycles.",
        }
    dt, cc, yy, ee, ex = (
        offsets[local],
        cycle[local] - center,
        y[local],
        e[local],
        exp[local],
    )
    reference = trapezoid(dt, ex, 0.0, None, duration, shape["ingress_fraction"])
    if (
        np.max(abs(yy - shape["baseline"] + shape["depth"] * reference) / (ee * factor))
        > 7.0
    ):
        return {
            "status": "not_evaluated",
            "reason": "Large nearby residuals make a Gaussian timing grid unreliable.",
        }
    weights = 1.0 / (ee * factor) ** 2
    centered = np.average(yy, weights=weights) - yy
    span = np.ptp(t) / period
    # The shift of the crossing nearest the data midpoint is approximately
    # orthogonal to period. Use integrated templates at the actual exposures.
    dx, dp = np.mgrid[-0.25:0.25:19j, -0.7:0.7:19j]
    shift, delta = dx.ravel() * width, dp.ravel() * width / span
    allowed = (period + delta >= limits[0]) & (period + delta <= limits[1])
    if not np.all(allowed):
        return {
            "status": "not_evaluated",
            "reason": "The chosen period boundaries truncate the timing grid.",
        }
    templates = [
        (width * r / (1.0 - i), i)
        for i in (0.06, 0.15, 0.29, 0.42)
        for r in (0.85, 1.0, 1.15)
        if width * r / (1.0 - i) <= min(max_duration, 0.26 * (period + delta.min()))
    ]
    if len(templates) < 4:
        return {
            "status": "not_evaluated",
            "reason": "The duration limit leaves too few distinct contact shapes.",
        }
    ll = np.empty((len(templates), len(delta)))
    chunk = max(1, 90000 // len(dt))
    for a in range(0, len(delta), chunk):
        block = slice(a, a + chunk)
        offset = dt[None, :] - shift[block, None] - cc * delta[block, None]
        for j, (d, i) in enumerate(templates):
            q = trapezoid(offset, ex, 0.0, None, d, i)
            # Profile the independent depth and common level analytically.
            norm = (q * q) @ weights - (q @ weights) ** 2 / weights.sum()
            projection = np.maximum(0.0, q @ (weights * centered))
            ll[j, block] = 0.5 * projection**2 / np.maximum(norm, 1e-12)
    natural = np.exp(ll - ll.max()).sum(axis=0)
    prob = natural / natural.sum()
    # Reject a truncated or sub-grid likelihood. A narrow, high-SNR peak is
    # better handled by the continuous contact fit and its local covariance.
    edge = (abs(dx.ravel()) >= 0.249) | (abs(dp.ravel()) >= 0.699)
    grid = {
        "reference_epoch": epoch,
        "reference_period_days": period,
        "templates": len(templates),
        "cells": len(delta),
        "edge_mass": float(prob[edge].sum()),
        "period_step_days": float(delta[1] - delta[0]),
    }
    if grid["edge_mass"] > 0.1 or prob.max() > 0.5:
        return {
            **grid,
            "status": "not_evaluated",
            "reason": "Timing peak is at a grid edge or narrower than the numerical resolution.",
        }
    changes = np.column_stack([shift - center * delta, delta])
    mean = prob @ changes
    # Averaging two well separated local optima can land in a likelihood
    # trough. Retain the original fit if the mean lies outside the supported
    # region or would change the crossing by more than half a duration.
    nearest = int(
        np.argmin((shift - prob @ shift) ** 2 + ((delta - mean[1]) * span) ** 2)
    )
    grid["mean_delta_chi2"] = float(2.0 * (ll.max() - ll[:, nearest].max()))
    if (
        grid["mean_delta_chi2"] > 6.0
        or np.max(abs(mean[0] + cycle * mean[1])) > 0.5 * duration
    ):
        return {
            **grid,
            "status": "not_evaluated",
            "reason": "The neighboring timing solutions disagree.",
        }
    centered_changes = changes - mean
    cov = (centered_changes.T * prob) @ centered_changes
    if cov[1, 1] < (0.5 * grid["period_step_days"]) ** 2:
        return {
            **grid,
            "status": "not_evaluated",
            "reason": "The period peak is underresolved on the local grid.",
        }
    return {
        **grid,
        "status": "measured",
        "epoch": epoch + mean[0],
        "period_days": period + mean[1],
        "timing_cov_days2": cov.tolist(),
    }
