"""Limits on interpreting a local static binary fit. No planet probabilities."""

from __future__ import annotations

import math

import numpy as np

from .lens_fit import Data
from .lens_physics import binary_magnification

_WINDOWS = (1, 5, 20, 100)
_GAP_MULTIPLE = 10.0
_PEAK_LIMIT = 8.0
_BIC_LIMIT = 10.0
_PATH_LIMIT = 1.0
_REASONS = {
    "optimizer": "The binary solution did not converge or reached a fit boundary.",
    "competitive": "Distinct binary geometries fit comparably well.",
    "single": "The improvement over one lens is weak.",
    "two_source": "The improvement over two sources is weak or untested.",
    "parallax": "The improvement over single-lens parallax is weak or untested.",
    "fit": "The binary fit leaves excess scatter or has no residual degrees of freedom.",
    "structure": "Large residuals remain in at least one band.",
    "leverage": "Removing one measurement leaves little support over a single lens at fixed parameters.",
    "ratio": "Changing the mass ratio by a factor of two fits comparably well or better.",
    "incomplete": "The numerical checks could not all be evaluated.",
}


def _strongest(data: Data, residual):
    """Largest signed residual sum divided by sqrt(n), on one side of large gaps."""
    peak = None
    for band, rows in data.groups.items():
        t = data.t[rows]
        z = residual[rows]
        # prepare() sorts each band and retains only distinct epochs.
        dt = np.diff(t)
        gap = _GAP_MULTIPLE * np.median(dt) if len(dt) else math.inf
        segment = np.r_[0, np.cumsum(dt > gap)]
        sums = np.r_[0.0, np.cumsum(z)]
        for n in _WINDOWS:
            if n > len(rows):
                break
            valid = segment[n - 1 :] == segment[: len(rows) + 1 - n]
            if not np.any(valid):
                continue
            value = (sums[n:] - sums[:-n]) / math.sqrt(n)
            i = int(np.argmax(np.where(valid, abs(value), -1.0)))
            score = float(value[i])
            if peak is None or abs(score) > abs(peak["score"]):
                peak = {
                    "band": band,
                    "points": n,
                    "start": float(data.origin + t[i]),
                    "end": float(data.origin + t[i + n - 1]),
                    "score": score,
                }
    return peak


def _residual(data: Data, best: dict, q: float):
    model = binary_magnification(
        data.t + data.origin,
        exposure_s=data.exp * 86400,
        nodes=best["integration_nodes"],
        q=q,
        **{k: best[k] for k in ("epoch", "t_e_days", "u0", "s", "alpha_rad", "rho")},
    )
    return data.project(model - 1)


def _trial(data, best, ratio):
    q = float(best["q"] * ratio)
    row = {"q": q, "status": "outside_bounds", "delta_chi2": None}
    if 1.0e-7 <= q <= 1.0:
        row["status"] = "unavailable"
        try:
            z = _residual(data, best, q)
            delta = float(z @ z - best["chi2"])
            if math.isfinite(delta):
                row.update(status="evaluated", delta_chi2=delta)
        except (
            ArithmeticError,
            RuntimeError,
            ValueError,
            np.linalg.LinAlgError,
            ImportError,
            OSError,
        ):
            pass
    return row


def check_solution(data: Data, binary: dict, reference_residual: np.ndarray) -> dict:
    """Test the binary over the ordinary preferred single lens on all fitted rows.

    All fits use the same scaled errors. Keep the original penalty and parameters
    when examining leverage. At altered q refit per-band source and baseline
    fluxes only. A passing check cannot establish uniqueness or measure errors.
    """
    best = binary["best"]
    issues = []
    if not best["converged"] or best["at_bound"]:
        issues.append("optimizer")
    if binary["competing_geometries"]:
        issues.append("competitive")
    for key, reason in (
        ("delta_bic", "single"),
        ("delta_bic_vs_two_source", "two_source"),
        ("delta_bic_vs_parallax", "parallax"),
    ):
        if (
            best.get(key) is None
            or not math.isfinite(best[key])
            or best[key] <= _BIC_LIMIT
        ):
            issues.append(reason)
    limit = max(1.2, 1 + 5 * math.sqrt(2 / best["dof"])) if best["dof"] > 0 else None
    reduced = best.get("reduced_chi2")
    if not limit or reduced is None or not math.isfinite(reduced) or reduced > limit:
        issues.append("fit")
    out = {
        "reduced_chi2_limit": limit,
        "bic_limit": _BIC_LIMIT,
        "residual_limit": _PEAK_LIMIT,
        "window_points": list(_WINDOWS),
        "gap_multiple": _GAP_MULTIPLE,
        "ratio_delta_chi2_limit": _PATH_LIMIT,
        "largest_residual": None,
        "strongest_point": None,
        "trials": {},
    }
    try:
        z = _residual(data, best, best["q"])
        replay_chi2 = float(z @ z)
        if not math.isfinite(replay_chi2) or not math.isclose(
            replay_chi2, best["chi2"], rel_tol=1e-7, abs_tol=1e-6
        ):
            raise ArithmeticError(
                "The binary could not be reproduced at its stored parameters."
            )
        peak = _strongest(data, z)
        out["largest_residual"] = peak
        if abs(peak["score"]) > _PEAK_LIMIT:
            issues.append("structure")
        improvement = reference_residual**2 - z**2
        i = int(np.argmax(improvement))
        after = float(best["delta_bic"] - improvement[i])
        out["strongest_point"] = {
            "epoch": float(data.origin + data.t[i]),
            "band": str(data.band[i]),
            "delta_chi2": float(improvement[i]),
            "remaining_delta_bic": after,
        }
        if after <= _BIC_LIMIT and "single" not in issues:
            issues.append("leverage")
        trials = {k: _trial(data, best, r) for k, r in (("half", 0.5), ("double", 2.0))}
        out["trials"] = trials
        if any(
            t["delta_chi2"] is not None and t["delta_chi2"] <= _PATH_LIMIT
            for t in trials.values()
        ):
            issues.append("ratio")
        if any(t["status"] == "unavailable" for t in trials.values()):
            issues.append("incomplete")
    except (
        ArithmeticError,
        RuntimeError,
        ValueError,
        np.linalg.LinAlgError,
        ImportError,
        OSError,
    ):
        issues.append("incomplete")
    out.update(
        status="unconstrained" if issues else "local_fit",
        issues=issues,
        reasons=[_REASONS[i] for i in issues],
    )
    return out
