"""Frozen host-level experiments, not an accuracy claim about unretrieved data."""
from __future__ import annotations

from dataclasses import replace
import math

import numpy as np

from .models import SearchConfig
from .science import TIME_OFFSET, coverage, phase_distance
from .storage import digest

SCORE_POLICY = {
    "version": 2, "period_relative_tolerance": 0.001,
    "maximum_epoch_drift_durations": 1, "aliases": [0.5, 2.0],
    "host_split": {"development": .6, "tuning": .2, "sealed": .2},
    "false_alarm_controls": "Gaussian draws with measured uncertainties; conditional on this noise model only",
    "unlabelled_policy": "Review workload, never known negatives",
    "known_fp_policy": "Only recovery of the labelled signal is a labelled false-positive survival",
    "confidence_intervals": "95% percentile bootstrap, resampling whole hosts; 1000 draws",
    "coverage_policy": "Actual in-transit points and independent transit epochs, fixed before search",
}


def stable_seed(seed, *parts):
    return int(digest([seed, *parts])[:16], 16)


def host_split(host, seed):
    value = stable_seed(seed, "host-split", host) / 2**64
    return "development" if value < .6 else "tuning" if value < .8 else "sealed"


def injection_truth(host, index, seed, config):
    rng = np.random.default_rng(stable_seed(seed, "injection", host, index))
    period = float(np.exp(rng.uniform(np.log(config.min_period), np.log(config.max_period))))
    # Deliberately span durations/depths the search may not recover. Do not select
    # injections by observed coverage or reroll phases until a transit is sampled.
    duration = min(float(np.exp(rng.uniform(np.log(.5), np.log(8)))), period * 24 * .2)
    depth = float(np.exp(rng.uniform(np.log(100), np.log(30000))))
    impact = float(rng.uniform(0, .85))
    radius = math.sqrt(depth / 1e6)
    axis = math.sqrt(impact ** 2 + ((1 + radius) ** 2 - impact ** 2) / math.sin(math.pi * duration / 24 / period) ** 2)
    return {"period": period, "epoch_bjd_tdb": float(2460900 + rng.uniform(0, period)),
            "duration_hours": duration, "depth_ppm": depth, "impact": impact, "a_over_rstar": axis,
            "limb_darkening": {b: [.3, .2] for b in "ugrizy"}, "eccentricity": 0,
            "assumptions": "Circular orbit; nominal depth is (Rp/Rstar)^2; illustrative quadratic LD, not a stellar-population model"}


def match(candidate, truth, span):
    if not truth.get("period"):
        return "unlabelled"
    ratio = candidate["period"] / truth["period"]
    kind, factor = "unmatched", None
    for f, name in ((1., "exact"), (.5, "half_period_alias"), (2., "double_period_alias")):
        if abs(ratio / f - 1) <= SCORE_POLICY["period_relative_tolerance"]:
            kind, factor = name, f
            break
    if factor is None:
        return kind
    if not truth.get("epoch_bjd_tdb") or not truth.get("duration_hours"):
        return "period_only" if factor == 1 else kind + "_period_only"
    duration = truth["duration_hours"] / 24
    # Compare the recovered transit center with the published ephemeris using
    # its period. Folding by the fitted period would accumulate its error over
    # the arbitrary years since the published epoch, outside the observed span.
    reference_period = truth["period"] * min(1., factor)
    epoch_delta = float(abs(phase_distance([candidate["epoch_bjd_tdb"]], reference_period, truth["epoch_bjd_tdb"])[0]))
    drift = span * abs(ratio / factor - 1)
    if epoch_delta > duration or epoch_delta + drift > duration:
        return "period_match_epoch_mismatch"
    return kind


def score(result, truth, curve, config: SearchConfig):
    span = float(np.ptp(curve.time)) if curve is not None else 0.
    matches = [{"rank": c["rank"], "match": match(c, truth, span), "snr": c["snr"],
                "passes_screen": c["passes_screen"], "evidence_eligible": not c["evidence"]["concerns"]}
               for c in result.get("candidates", [])]
    cov = None
    if curve is not None and truth.get("epoch_bjd_tdb") and truth.get("duration_hours") and truth.get("period"):
        cov = coverage(curve, truth["period"], truth["epoch_bjd_tdb"] - TIME_OFFSET, truth["duration_hours"] / 24, config)
    return {"matches": matches, "truth_coverage": cov,
            "recovered": any(m["match"] == "exact" and m["passes_screen"] for m in matches),
            "top_peak_recovered": bool(matches and matches[0]["match"] == "exact" and matches[0]["passes_screen"]),
            "period_only_recovered": any(m["match"] == "period_only" and m["passes_screen"] for m in matches),
            "alias_recovered": any(m["match"] in {"half_period_alias", "double_period_alias"} and m["passes_screen"] for m in matches),
            "any_pass": any(c["passes_screen"] for c in result.get("candidates", []))}


def control_curve(curve, kind, seed, host):
    rng = np.random.default_rng(stable_seed(seed, "control", host, kind))
    baseline = np.empty(len(curve.time))
    for band in np.unique(curve.band):
        mask = curve.band == band
        baseline[mask] = np.median(curve.flux[mask])
    if kind == "gaussian":
        flux = baseline + rng.normal(size=len(baseline)) * curve.error
    elif kind == "inverted":
        flux = 2 * baseline - curve.flux
    elif kind == "night_sign_flip":
        # One multiplier per local observing night, shared across filters. Retains
        # within-night covariance; it is a sensitivity test, not a proven null.
        nights, inverse = np.unique(np.floor(curve.native_mjd - .5), return_inverse=True)
        flux = baseline + (curve.flux - baseline) * rng.choice([-1, 1], len(nights))[inverse]
    else:
        raise ValueError("Unknown control")
    return replace(curve, flux=flux, metadata={**curve.metadata, "control": kind})


def rate(rows, predicate, denominator=lambda _: True, *, seed=1729):
    selected = [r for r in rows if denominator(r)]
    hosts = sorted({r["host"] for r in selected})
    numerator = sum(bool(predicate(r)) for r in selected)
    result = {"numerator": numerator, "denominator": len(selected), "hosts": len(hosts),
              "fraction": numerator / len(selected) if selected else None, "ci95": None}
    if len(hosts) >= 2:
        groups = {h: [r for r in selected if r["host"] == h] for h in hosts}
        counts = np.array([[sum(bool(predicate(r)) for r in groups[h]), len(groups[h])] for h in hosts])
        rng = np.random.default_rng(seed)
        samples = np.array([counts[rng.integers(0, len(hosts), len(hosts))].sum(axis=0) for _ in range(1000)])
        estimates = samples[:, 0] / samples[:, 1]
        result["ci95"] = np.quantile(estimates, [.025, .975]).tolist()
    result["uncertainty_note"] = ("Too few independent hosts for a useful population estimate" if len(hosts) < 20 else
                                  "Host bootstrap is conditional on this selected cohort")
    if numerator in {0, len(selected)}:
        result["boundary_note"] = "A degenerate bootstrap interval does not establish zero or perfect population performance"
    return result


def summarize(rows, *, seed=1729):
    def recovered(r):
        return r.get("score", {}).get("recovered", False)
    def passing(r):
        return r.get("score", {}).get("any_pass", False)
    def eligible(r):
        return bool((r.get("score", {}).get("truth_coverage") or {}).get("eligible"))
    groups = {k: [r for r in rows if r["kind"] == k] for k in
              ("injection", "confirmed", "candidate", "false_positive", "unlabelled", "gaussian", "inverted", "night_sign_flip")}
    metrics = {
        "injection_recovery_all": rate(groups["injection"], recovered, seed=seed),
        "injection_recovery_covered": rate(groups["injection"], recovered, eligible, seed=seed),
        "confirmed_recovery_all": rate(groups["confirmed"], recovered, seed=seed),
        "confirmed_recovery_covered": rate(groups["confirmed"], recovered, eligible, seed=seed),
        "confirmed_period_only": rate(groups["confirmed"], lambda r: r.get("score", {}).get("period_only_recovered", False), seed=seed),
        "known_false_positive_survival": rate(groups["false_positive"], lambda r: any(
            m["passes_screen"] and m["match"] in {"exact", "period_only", "half_period_alias", "double_period_alias",
                                                    "half_period_alias_period_only", "double_period_alias_period_only"}
            for m in r.get("score", {}).get("matches", [])), lambda r: r.get("state") == "complete", seed=seed),
        "unlabelled_review_workload": rate(groups["unlabelled"], passing, seed=seed),
        "gaussian_null_false_alarm": rate(groups["gaussian"], passing, lambda r: r.get("state") == "complete", seed=seed),
        "inverted_control_pass_rate": rate(groups["inverted"], passing, lambda r: r.get("state") == "complete", seed=seed),
        "night_flip_control_pass_rate": rate(groups["night_sign_flip"], passing, lambda r: r.get("state") == "complete", seed=seed),
        "candidate_recovery_exploratory": rate(groups["candidate"], recovered, seed=seed),
    }
    thresholds = []
    for threshold in [3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20]:
        def passes(r, exact=False):
            return any(m["snr"] >= threshold and m["evidence_eligible"] and (not exact or m["match"] == "exact")
                       for m in r.get("score", {}).get("matches", []))
        thresholds.append({"snr_threshold": threshold,
                           "injection_recovery": rate(groups["injection"], lambda r: passes(r, True), seed=seed),
                           "gaussian_false_alarm": rate(groups["gaussian"], passes, lambda r: r.get("state") == "complete", seed=seed)})
    strata = {}
    bins = {"period": [0, 1, 3, 10, 100], "depth_ppm": [0, 500, 2000, 10000, 1e6],
            "magnitude": [0, 16, 18, 20, 22, 40], "in_transit_points": [0, 3, 5, 10, 20, 1e9]}
    for name, edges in bins.items():
        def value(r):
            if name == "magnitude":
                magnitudes = r.get("normalization", {}).get("median_magnitude_ab", {})
                return magnitudes.get("r", magnitudes.get("i"))
            if name == "in_transit_points":
                return (r.get("score", {}).get("truth_coverage") or {}).get(name)
            return r.get("truth", {}).get(name)
        strata[name] = [{"lower": lo, "upper": hi,
                         **rate(groups["injection"], recovered,
                                lambda r: value(r) is not None and lo <= value(r) < hi, seed=seed)}
                        for lo, hi in zip(edges[:-1], edges[1:])]
    return {"metrics": metrics, "threshold_curve": thresholds, "strata": strata,
            "cases": len(rows), "failed_cases": sum(r.get("state") == "failed" for r in rows),
            "coverage_unknown": sum(r.get("score", {}).get("truth_coverage") is None for r in rows
                                    if r["kind"] in {"confirmed", "injection", "false_positive"}),
            "runtime_seconds": sum(r.get("runtime_seconds", 0) for r in rows),
            "policy": SCORE_POLICY, "claims": "No field precision or planet probability can be inferred from these controls"}


def compare_at_false_alarm(rows, *, seed=1729, budgets=(.01, .05, .1)):
    """Paired operating points on the same completed Gaussian-control hosts.

    Threshold choices are descriptive on a sealed report. Only a development or
    tuning report may produce a calibration config. Binomial bounds assume
    independent control hosts; shared field systematics are outside this null.
    """
    from scipy.stats import beta
    variants = sorted({r["variant"] for r in rows})
    if len(variants) != 2:
        return []
    controls = {v: {r["host"]: r for r in rows if r["variant"] == v and r["kind"] == "gaussian" and r["state"] == "complete"} for v in variants}
    common = sorted(set(controls[variants[0]]) & set(controls[variants[1]]))
    n = len(common)
    def passed(row, threshold, exact=False):
        return any(m["evidence_eligible"] and m["snr"] >= threshold and (not exact or m["match"] == "exact")
                   for m in row.get("score", {}).get("matches", []))
    result = []
    for budget in budgets:
        item = {"target_gaussian_false_alarm": budget, "common_control_hosts": n, "operating_points": {},
                "interpretation": "Conditional Gaussian null; thresholds must be chosen before sealed evaluation"}
        for variant in variants:
            choice = None
            for threshold in [3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20]:
                k = sum(passed(controls[variant][h], threshold) for h in common)
                upper = float(beta.ppf(.95, k + 1, n - k)) if n and k < n else 1.
                if upper <= budget:
                    choice = {"snr_threshold": threshold, "false_alarms": k, "control_hosts": n,
                              "one_sided_95_upper": upper,
                              "injection_recovery": rate([r for r in rows if r["variant"] == variant and r["kind"] == "injection"],
                                                         lambda r: passed(r, threshold, True), seed=seed)}
                    break
            item["operating_points"][variant] = choice
        item["status"] = "comparable" if all(item["operating_points"].values()) else "insufficient_controls_or_threshold_range"
        if item["status"] == "comparable":
            left, right = variants
            thresholds = {v: item["operating_points"][v]["snr_threshold"] for v in variants}
            by_variant = {v: {(r["host"], r["case"]): r for r in rows if r["variant"] == v and r["kind"] == "injection"} for v in variants}
            keys = set(by_variant[left]) & set(by_variant[right])
            hosts = sorted({k[0] for k in keys})
            counts = np.array([[sum(int(passed(by_variant[right][k], thresholds[right], True)) -
                                   int(passed(by_variant[left][k], thresholds[left], True)) for k in keys if k[0] == h),
                                sum(k[0] == h for k in keys)] for h in hosts])
            if len(hosts) >= 2:
                rng = np.random.default_rng(seed)
                draws = np.array([counts[rng.integers(0, len(hosts), len(hosts))].sum(axis=0) for _ in range(1000)])
                item["paired_recovery_difference"] = {"right": right, "left": left,
                    "difference": float(counts[:, 0].sum() / counts[:, 1].sum()),
                    "ci95": np.quantile(draws[:, 0] / draws[:, 1], [.025, .975]).tolist(), "hosts": len(hosts)}
        result.append(item)
    return result
