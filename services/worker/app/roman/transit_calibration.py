"""Conditional Monte Carlo calibration of one periodic search on one star."""

from __future__ import annotations

import hashlib

import numpy as np
from scipy.stats import binomtest

from .transit_data import bright_excursions, normalize, select_samples, signal_window
from .transit_search import grid_plan, periodic_peaks


def sample_digest(s, prior_mask):
    """Hash the ordered, usable native scan measurements, including the previous masks."""
    digest = hashlib.sha256()
    for a in (s.time, s.raw, s.error, s.exposure):
        digest.update(np.ascontiguousarray(a, dtype="<f8").tobytes())
    digest.update(np.ascontiguousarray(prior_mask, dtype="u1").tobytes())
    return digest.hexdigest()


def _stretches(t, gap, block_days):
    """Only permute data within visits that have several exchangeable blocks."""
    edges = np.r_[0, np.flatnonzero(np.diff(t) > gap) + 1, len(t)]
    groups = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        span = t[hi - 1] - t[lo]
        count = min((hi - lo) // 3, int(np.floor(span / block_days)))
        if count >= 3:
            groups.append((int(lo), int(hi), int(count)))
    return groups


def _permutation(rng, t, groups):
    """Shuffle variable-duration contiguous blocks without replacing measurements."""
    permutation = np.arange(len(t))
    for lo, hi, count in groups:
        # Jitter boundaries to avoid phase-locking at integer period/block ratios.
        relative_widths = rng.uniform(0.7, 1.3, count)
        fraction = np.cumsum(relative_widths[:-1]) / relative_widths.sum()
        boundaries = t[lo] + fraction * (t[hi - 1] - t[lo])
        edges = np.r_[lo, np.searchsorted(t, boundaries), hi]
        blocks = np.concatenate(
            [np.arange(edges[j], edges[j + 1]) for j in rng.permutation(count)]
        )
        permutation[lo:hi] = blocks
    return permutation


def permutation_test(curve, signal, cfg, trials, seed, block_days, cancel, progress):
    result = {
        "status": "not_evaluated",
        "source_id": curve.source_id,
        "band": signal["band"],
        "trials": trials,
        "seed": seed,
        "flags": [],
    }
    try:
        s, _ = select_samples(curve, signal["band"], strict=True)
        s = s.subset(~bright_excursions(s))
        mask = np.zeros(len(s.time), bool)
        for previous in signal.get("previous_windows", []):
            mask |= signal_window(s, previous)
        if (~mask).sum() < 24:
            return {**result, "reason": "Too few usable observations for a block test."}
        digest = sample_digest(s, mask)
        if signal.get("scan_sha256") and signal["scan_sha256"] != digest:
            return {
                **result,
                "reason": "Use the original search measurements for calibration.",
            }
        y, e, _, audit = normalize(s, mask, half_width=cfg.trend_half_width_days)
    except ValueError as exc:
        return {**result, "reason": str(exc)}
    t, exp = s.time[~mask], s.exposure[~mask]
    y, e = y[~mask], e[~mask]
    grid = grid_plan(t, cfg)
    n = sum(row["periods"] for row in grid)
    if not grid or n > cfg.max_trial_periods or n * len(t) > cfg.max_trial_samples:
        return {
            **result,
            "reason": "The original period scan is unavailable or exceeds the search budget.",
        }
    if block_days is None:
        block_days = max(
            0.2, 2.0 * signal["duration_hours"] / 24.0, 8.0 * np.median(np.diff(t))
        )
    groups = _stretches(t, audit["gap_days"], block_days)
    blocks = sum(count for _, _, count in groups)
    shuffled = sum(hi - lo for lo, hi, _ in groups)
    result.update(
        {
            "block_days": float(block_days),
            "blocks": blocks,
            "shuffled_points": shuffled,
            "stretches": len(groups),
            "total_points": len(t),
            "scan_sha256": digest,
            "trial_periods": n,
        }
    )
    if blocks < 8 or shuffled < 0.7 * len(t):
        return {
            **result,
            "reason": "Need at least eight time blocks covering 70% of the selected data.",
        }
    if cancel:
        cancel()
    observed = signal.get("scan_snr")
    factor = signal.get("scan_red_noise_factor")
    if not observed or not factor or not signal.get("scan_sha256"):
        # Older evidence has no recorded scan-stage noise factor or fingerprint.
        # Require a matching period, phase and scan strength before using it.
        if abs(signal["baseline_end"] - np.max(s.time + s.exposure * 0.5)) > 1.0e-7:
            return {
                **result,
                "reason": "Use the original observation window for calibration.",
            }
        period = signal["period_days"]
        duration = signal["duration_hours"] / 24.0
        for peak in periodic_peaks(t, y, e, exp, grid, cfg):
            phase = (
                peak.epoch - signal["epoch"] + 0.5 * period
            ) % period - 0.5 * period
            if (
                abs(phase) < duration
                and abs(peak.period - period) * np.ptp(t) < period * duration
                and (observed is None or np.isclose(peak.score, observed, rtol=0.001))
            ):
                observed, factor = peak.score, peak.scan_factor
                break
        else:
            return {
                **result,
                "reason": "Could not reproduce the original peak under this configuration.",
            }
    target = float(observed / factor)
    if not np.isfinite(target) or target < cfg.min_snr * (1.0 - 1.0e-10):
        return {**result, "reason": "The original search statistic is unavailable."}
    standardized = (y - 1.0) / e
    rng = np.random.default_rng(seed)
    exceedances = 0
    for j in range(trials):
        if cancel:
            cancel()
        permutation = _permutation(rng, t, groups)
        synthetic = 1.0 + e * standardized[permutation]
        # The trial counts once if ANY eligible refined BLS peak meets or
        # exceeds the observed statistic. No physical fit or catalog veto.
        peaks = periodic_peaks(t, synthetic, e, exp, grid, cfg)
        if any(p.score / p.scan_factor >= target * (1.0 - 1e-12) for p in peaks):
            exceedances += 1
        if progress and ((j + 1) % max(1, trials // 100) == 0 or j + 1 == trials):
            progress(f"Transit calibration {j + 1}/{trials}")
    ci = binomtest(exceedances, trials).proportion_ci(
        confidence_level=0.95, method="exact"
    )
    if not exceedances:
        result["flags"].append(
            "No simulated scan crossed this threshold. The Monte Carlo resolution limits the estimate."
        )
    if signal["event_count"] < 3:
        result["flags"].append(
            "Only two observed events. A different integer cycle count may fit."
        )
    if block_days < signal["duration_hours"] / 24.0:
        result["flags"].append("The chosen block is shorter than the fitted duration.")
    if block_days >= signal["period_days"]:
        result["flags"].append("The selected block may retain periodic repetitions.")
    if shuffled < len(t):
        result["flags"].append("Short stretches remain fixed in every draw.")
    result.update(
        {
            "status": "measured",
            "statistic": "Any eligible red-noise adjusted BLS score across the configured period range",
            "observed_score": target,
            "exceedances": exceedances,
            "p_value": (exceedances + 1.0) / (trials + 1.0),
            "resolution": 1.0 / (trials + 1.0),
            "ci95": [float(ci.low), float(ci.high)],
            "interval": "Exact binomial 95% interval for the simulation exceedance rate",
            "min_period_days": cfg.min_period_days,
            "max_period_days": cfg.max_period_days,
            "limitations": [
                "Conditional on this star, filter, period grid, normalization and prior masks.",
                "Measured dimmings remain in the shuffled residuals. Correlation within each block is approximate.",
                "Time stamps and errors remain fixed. Nonstationary systematics can violate block exchangeability.",
                "The interval covers Monte Carlo uncertainty alone. Other stars, revisions, and astrophysical false positives are outside this test.",
                "This statistic cannot establish planetary origin or novelty.",
            ],
        }
    )
    return result
