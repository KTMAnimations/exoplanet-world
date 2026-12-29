"""Targeted, deterministic static binary-lens fits with VBMicrolensing."""

from __future__ import annotations

import math
from importlib.metadata import PackageNotFoundError, version

import numpy as np
from scipy.optimize import least_squares

from .lens_fit import summary
from .lens_physics import binary_magnification, binary_solver


def _merge_sites(data, fit, anomaly):
    """Recover a feature split by gaps or alternating observing sites."""
    if anomaly is None or anomaly["sign"] == "unknown":
        return anomaly
    signed = fit.residual * (1 if anomaly["sign"] == "positive" else -1)
    center = anomaly["epoch"] - data.origin
    width = anomaly["duration_hours"] / 24
    radius = min(0.1 * fit.model["t_e_days"], 4 * width)
    rows = np.flatnonzero((signed >= 2.5) & (np.abs(data.t - center) <= radius))
    if len(rows) < 4 or np.ptp(data.t[rows]) <= width:
        return anomaly
    # Do not merge an unrelated excursion after a gap longer than the trigger.
    breaks = np.flatnonzero(np.diff(data.t[rows]) > 1.5 * width) + 1
    rows = min(np.split(rows, breaks), key=lambda ix: np.min(abs(data.t[ix] - center)))
    if np.ptp(data.t[rows]) <= width:
        return anomaly
    return {
        **anomaly,
        "epoch": data.origin + np.average(data.t[rows], weights=signed[rows]),
        "duration_hours": 24 * np.ptp(data.t[rows]),
    }


def _stratify(data, single, anomaly, limit):
    """Preserve peak and anomaly sampling alongside a survey-wide control grid."""
    model = single.model
    n = len(data.t)
    if n <= limit:
        return data, np.ones(n)
    t0 = model["offset_days"]
    width = model["fwhm_days"]
    if anomaly is not None:
        ta = anomaly["epoch"] - data.origin
        wa = max(anomaly["duration_hours"] / 24, 3 * data.cadence)
    else:
        ta, wa = t0, width / 2
    selected = set()

    def sample(rows, count):
        if len(rows):
            selected.update(
                rows[np.linspace(0, len(rows) - 1, min(len(rows), count), dtype=int)]
            )

    # Narrow residuals can span a gap between observing sites. Keep strong
    # epochs from every band, even if the trigger window saw only one wing.
    for ix in data.groups.values():
        near = ix[np.abs(data.t[ix] - ta) < max(3 * wa, 0.1 * model["t_e_days"])]
        significant = near[np.abs(single.residual[near]) >= 3]
        sample(significant, max(4, limit // (3 * len(data.groups))))
    sample(np.flatnonzero(abs(data.t - ta) < 2 * wa), limit // 3)
    sample(np.flatnonzero(abs(data.t - t0) < width), limit // 4)
    for ix in data.groups.values():
        sample(ix, max(3, round(len(ix) / n * 0.4 * limit)))
    rows = np.array(sorted(selected))
    # Area weights approximate the original objective during local optimization.
    # The reported chi-square always uses every retained point and its own error.
    weights = np.ones(len(rows))
    for b, ix in data.groups.items():
        sel = np.flatnonzero(data.band[rows] == b)
        indices = np.searchsorted(ix, rows[sel])
        edges = np.r_[0, (indices[:-1] + indices[1:] + 1) // 2, len(ix)]
        weights[sel] = np.diff(edges)
    return data.subset(rows), weights


def _seeds(m, anomaly):
    """Minor/major-image perturbation seeds, plus stellar-ratio competitors."""
    u0 = m["u0"]
    te = m["t_e_days"]
    base = [1.0, math.log(u0), math.log(te)]
    rho = np.clip(m.get("rho") or 0.001, 1e-4, 0.005)
    if anomaly is None:
        for q in (3e-5, 0.001, 0.03, 0.2):
            for s in (0.65, 0.94, 1.06, 1.55):
                for alpha in np.arange(8) * (math.pi / 4):
                    yield base + [math.log(s), math.log(q), alpha, math.log(rho)]
        return
    tau = (anomaly["epoch"] - m["epoch"]) / te
    u = math.hypot(u0, tau)
    a = math.atan2(u0, -tau)
    major = (math.sqrt(4 + u * u) + u) / 2
    # These analytic image locations are only starting points. A resolved
    # bump can occur substantially off the axis or opposite a close caustic.
    scale = anomaly["duration_hours"] / (24 * te)
    q_guess = np.clip((scale * abs(math.sin(a)) / 3) ** 2, 1e-6, 0.02)
    for s0, angle in ((major, a), (1 / major, a + math.pi)):
        for q in (1e-5, 1e-4, 5e-4, 0.003, 0.02, 0.15, q_guess):
            reach = min(0.2, math.sqrt(q))
            for dx, dy in (
                (0, 0),
                (-1.5, 0),
                (1.5, 0),
                (-3, 0),
                (3, 0),
                (0, -1),
                (0, 1),
                (-2, -1),
                (2, 1),
                (-2, 1),
                (2, -1),
            ):
                s = s0 + dx * reach
                alpha = angle + dy * min(0.8, reach / max(0.03, u))
                if 0.1 < s < 10:
                    yield base + [math.log(s), math.log(q), alpha, math.log(rho)]
                    # A large source can smooth out both caustic crossings.
                    if abs(dx) <= 1.5 and abs(dy) <= 1 and q <= 0.003:
                        radius = np.clip(max(0.5 * scale, math.sqrt(q)), 0.01, 0.05)
                        yield base + [math.log(s), math.log(q), alpha, math.log(radius)]


def _physical(p, origin, time_unit):
    return {
        "epoch": origin + (p[0] - 1) * time_unit,
        "u0": math.exp(p[1]),
        "t_e_days": math.exp(p[2]),
        "s": math.exp(p[3]),
        "q": math.exp(p[4]),
        "alpha_rad": p[5] % (2 * math.pi),
        "rho": math.exp(p[6]),
    }


def _different(p, r):
    angle = abs(math.remainder(p[5] - r[5], 2 * math.pi))
    return abs(p[3] - r[3]) > 0.035 or abs(p[4] - r[4]) > 0.9 or angle > 0.15


def _starts(ranked, count):
    """Ensure close and wide solutions can compete even with unequal seed scores."""
    selected = []
    for wide in (False, True):
        best = next((p for _, p in ranked if (p[3] >= 0) == wide), None)
        if best is not None:
            selected.append(best)
    # Resolved sources and nearly point-like sources can occupy distinct
    # basins even for similar (s, q, alpha). Keep a seed for each morphology.
    if len(selected) < count and ranked:
        extended = next(
            (
                p
                for _, p in ranked
                if math.exp(p[6]) >= 0.008 and all(p != other for other in selected)
            ),
            None,
        )
        if extended is not None and all(math.exp(p[6]) < 0.008 for p in selected):
            selected.append(extended)
    for _, p in ranked:
        if len(selected) >= count:
            break
        if all(_different(p, r) for r in selected):
            selected.append(p)
    return selected


def fit_binary(data, single, reference, anomaly, config):
    """Rank an image-centered grid, locally optimize, then compare on full data."""
    try:
        coarse, local, final = binary_solver(3e-4), binary_solver(2e-5), binary_solver()
        library = version("VBMicrolensing")
    except (ImportError, OSError, PackageNotFoundError) as exc:
        return {
            "status": "unavailable",
            "reason": "VBMicrolensing is unavailable. No binary fit was made.",
            "error_type": type(exc).__name__,
        }
    m = single.model
    anomaly = _merge_sites(data, single, anomaly)
    sub, weights = _stratify(data, single, anomaly, config.binary_grid_points)
    # A relative step in an absolute Julian date can exceed the duration of
    # the anomaly. Scale the epoch coordinate about the fitted event.
    unit = 0.1 * m["t_e_days"]
    centered = sub.t - m["offset_days"]
    root_weights = np.sqrt(weights)
    failures = 0

    def objective(p, engine=local):
        nonlocal failures
        try:
            x = (
                binary_magnification(centered, **_physical(p, 0.0, unit), engine=engine)
                - 1
            )
            return root_weights * sub.project(x, weights=weights)
        except (ArithmeticError, RuntimeError, ValueError):
            failures += 1
            return np.full_like(sub.t, 1e12)

    ranked = []
    for p in _seeds(m, anomaly):
        residual = objective(p, coarse)
        if np.all(np.isfinite(residual)) and np.max(np.abs(residual)) < 1e12:
            ranked.append((np.dot(residual, residual), p))
    ranked.sort(key=lambda item: item[0])
    starts = _starts(ranked, config.binary_starts)
    bounds = (
        data.bounds[0] + [math.log(0.1), math.log(1e-7), -math.pi, math.log(1e-5)],
        data.bounds[1] + [math.log(10), 0.0, 3 * math.pi, math.log(2.0)],
    )
    for bound in bounds:
        bound[0] = 1 + (bound[0] - m["offset_days"]) / unit

    def optimize(p, budget):
        nonlocal failures
        try:
            result = least_squares(
                objective,
                np.clip(p, *bounds),
                bounds=bounds,
                max_nfev=budget,
                x_scale=[0.1, 0.04, 0.04, 0.015, 0.5, 0.04, 0.35],
                diff_step=2e-5,
                ftol=1e-6,
                xtol=1e-7,
            )
            params = _physical(result.x, m["epoch"], unit)
            # Integrate the final model in the exact same time frame as replay.
            crossing = params["rho"] * params["t_e_days"]
            nodes = 5 if np.max(data.exp) < crossing else 15
            x = (
                binary_magnification(
                    data.t + data.origin,
                    exposure_s=data.exp * 86400,
                    **params,
                    engine=final,
                    nodes=nodes,
                )
                - 1
            )
            fit = summary(data, "2L1S", params, x, k=7).model
            fit.update(
                {
                    "integration_nodes": nodes,
                    "configuration": "wide" if fit["s"] >= 1 else "close",
                    "converged": result.success,
                    "at_bound": bool(np.any(result.active_mask)),
                    "evaluations": result.nfev,
                    "delta_chi2": reference["chi2"] - fit["chi2"],
                    "delta_bic": reference["bic"] - fit["bic"],
                }
            )
            if np.isfinite(fit["chi2"]):
                return fit, result.x
        except (ArithmeticError, RuntimeError, ValueError, np.linalg.LinAlgError):
            failures += 1
        return None

    solutions = []
    for p in starts:
        attempt = optimize(p, config.binary_max_nfev)
        if attempt is not None:
            solutions.append(attempt)
    initial_count = len(sub.t)
    refinement_count = 0
    if solutions and initial_count < min(len(data.t), config.binary_refine_points):
        index = min(range(len(solutions)), key=lambda i: solutions[i][0]["chi2"])
        first, p = solutions[index]
        if first["delta_bic"] > 0:
            # Reoptimize on denser coverage. Keep the result only when the
            # exposure-integrated objective improves on the entire data set.
            sub, weights = _stratify(data, single, anomaly, config.binary_refine_points)
            centered = sub.t - m["offset_days"]
            root_weights = np.sqrt(weights)
            refinement_count = len(sub.t)
            refined = optimize(p, min(25, config.binary_max_nfev))
            if refined is not None and refined[0]["chi2"] < first["chi2"]:
                refined[0]["initial_chi2"] = first["chi2"]
                solutions[index] = refined
    candidates = [fit for fit, _ in solutions]
    diagnostics = {
        "solver": f"VBMicrolensing {library}",
        "grid": "image_locations" if anomaly else "central",
        "anomaly_epoch": anomaly["epoch"] if anomaly else None,
        "grid_evaluations": len(ranked),
        "starts": len(starts),
        "solver_failures": failures,
        "optimization_points": initial_count,
        "refinement_points": refinement_count,
        "comparison_points": len(data.t),
        "reference_model": reference["model"],
    }
    if not candidates:
        return {
            "status": "failed",
            "reason": "No valid binary-lens fit. Review the sampling and seeds.",
            **diagnostics,
        }
    candidates.sort(key=lambda r: r["chi2"])
    best = candidates[0]
    for item in candidates[1:]:
        item["delta_chi2_from_best"] = item["chi2"] - best["chi2"]
    competing = [
        row
        for row in candidates[1:]
        if row["delta_chi2_from_best"] < 25
        and (
            row["configuration"] != best["configuration"]
            or abs(math.log(row["q"] / best["q"])) > math.log(2)
            or abs(math.log(row["s"] / best["s"])) > math.log(1.03)
            or abs(math.remainder(row["alpha_rad"] - best["alpha_rad"], 2 * math.pi))
            > 0.15
        )
    ]
    return {
        "status": "fitted",
        **diagnostics,
        "best": best,
        "alternatives": candidates[1:],
        "competing_geometries": len(competing),
        "global_minimum_established": False,
    }
