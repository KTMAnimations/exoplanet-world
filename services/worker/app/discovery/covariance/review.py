"""Frozen whole-assessment review scorer used by the qualified survey path.

The score is an uncalibrated review logit. It never changes LEO measurements.
Missing/unsupported covariance evidence falls back to the original decision.
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..science import same_signal

TESTS = (
    "weak", "invalid_transits", "bad_shape", "non_unique", "chases", "dmm",
    "single_event", "bad_fit", "sinusoidal", "unphysical_duration",
    "asymmetric", "chi", "data_gapped", "odd_even", "vshaped", "large",
    "secondary",
)
GP_FEATURES = (
    "log_snr", "log_radius_earth", "impact", "log_radius_ratio",
    "log_density_ratio", "abs_log_density_ratio", "event_tail",
    "odd_even_sigma", "secondary_snr", "secondary_fraction",
    "log_duration_fraction", "log_period", "log_events",
    "box_physical_snr_ratio", "noise_jitter_fraction",
)
NATIVE_FEATURES = (
    "log_MES", "log_new_MES", "log_CHI", "log_N_transit",
    "retained_event_fraction", "mean_chases", "DMM", "SHP", "Fred",
    "single_event_fraction", "log_Rp", "transit_b", "transit_RpRs",
    "secondary_depth_fraction", "secondary_margin", "log_period", "log_depth",
    "odd_even_sigma",
) + tuple("concern_" + t for t in TESTS) + tuple("missing_check_" + t for t in TESTS)
FEATURES = GP_FEATURES + tuple("native_" + n for n in NATIVE_FEATURES) + (
    "native_clear", "gp_available", "native_available",
)


@lru_cache(maxsize=1)
def frozen():
    value = json.loads(Path(__file__).with_name("frozen_policy.json").read_text())
    import hashlib

    assert hashlib.sha256(json.dumps(value["model"], indent=2).encode()).hexdigest() == value["model_sha256"]
    if tuple(value["model"]["features"]) != FEATURES or value["threshold"] != 1.5:
        raise ValueError("Frozen covariance review schema changed")
    return value


def number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else np.nan


def log(value):
    value = number(value)
    return math.log(value) if value > 0 else np.nan


def native_features(candidate):
    metrics = candidate.get("vetting", {}).get("metrics", {})
    def v(key):
        return number(metrics.get(key))

    def ratio(a, b):
        return v(a) / v(b) if v(b) > 0 else np.nan
    odd = [v(key) for key in ("sig_dep", "transit_sig_dep", "trap_sig_dep")]
    values = [
        log(v("MES")), log(v("new_MES")), log(v("CHI")), log(v("N_transit")),
        ratio("new_N_transit", "N_transit"), v("mean_chases"), v("DMM"),
        v("SHP"), v("Fred"), ratio("max_SES", "MES"), log(v("Rp")),
        v("transit_b"), v("transit_RpRs"), ratio("dep_sec", "dep"),
        ratio("sig_sec", "Fred") - v("FA1"), log(v("per")), log(v("dep")),
        max((x for x in odd if np.isfinite(x)), default=np.nan),
    ]
    checks = {c["test"]: c.get("status") for c in candidate.get("vetting", {}).get("checks", [])}
    values += [float(checks.get(t) == "concern") for t in TESTS]
    values += [float(checks.get(t) not in {"clear", "concern"}) for t in TESTS]
    return np.asarray(values, dtype=float)


def native_eligible(candidate):
    vet = candidate.get("vetting", {})
    checks, metrics, thresholds = vet.get("checks", []), vet.get("metrics", {}), vet.get("thresholds", {})
    if len(checks) != len(TESTS) or {c.get("test") for c in checks} != set(TESTS):
        return False
    strength = number(thresholds.get("MES"))
    return bool(strength > 0 and number(metrics.get("MES")) >= strength
                and number(metrics.get("new_MES")) >= strength
                and number(metrics.get("new_N_transit")) >= 2)


def gp_eligible(candidate):
    a = candidate.get("joint_assessment", {})
    events = a.get("events", {})
    return bool(a.get("state") == "fit" and a.get("optimizer_success")
                and number(a.get("fixed_covariance_snr")) >= 7.1
                and .7 <= number(a.get("amplitude_scale_check")) <= 1.3
                and events.get("state") == "evaluated" and number(events.get("events")) >= 2)


def gp_features(candidate, row):
    a = candidate["joint_assessment"]
    events = a["events"]
    sec = a.get("other_phases", {}).get("max_other_phase") or {}
    noise = row.get("noise_fit", {}).get("parameters", [])
    ratio = number(a.get("density_ratio_to_catalogue_point"))
    tail = number(events.get("event_consistency_p_conditional_fixed_covariance"))
    return np.asarray([
        log(a.get("fixed_covariance_snr")), log(a.get("planet_radius_earth")),
        number(a.get("impact_parameter")), log(a.get("radius_ratio")), log(ratio),
        abs(log(ratio)), min(30, -log(max(1e-15, tail if np.isfinite(tail) else 0))),
        # Match the frozen training transform: unavailable odd/even is zero.
        # Converting None to NaN first makes `or 0` ineffective, and min(30,
        # NaN) then turns missing evidence into the maximum discrepancy.
        min(30, number(events.get("odd_even_sigma_full_covariance") or 0)),
        number(sec.get("snr_conditional_primary")),
        min(3, number(sec.get("depth_fraction_of_primary"))),
        log(a["duration_hours"] / 24 / a["period_days"]), log(a["period_days"]),
        log(events["events"]), number(candidate.get("snr", 0)) / a["fixed_covariance_snr"],
        noise[-1] / max(noise[0], noise[4]) if len(noise) == 7 else np.nan,
    ], dtype=float)


def predict(gp, native, row):
    if not ((gp and gp_eligible(gp)) or (native and native_eligible(native))):
        return None
    source = frozen()
    model = source["model"]
    x = np.r_[gp_features(gp, row) if gp and gp.get("joint_assessment", {}).get("events", {}).get("state") == "evaluated"
              else np.full(len(GP_FEATURES), np.nan),
              native_features(native) if native else np.full(len(NATIVE_FEATURES), np.nan),
              float(native is not None and native.get("vetting", {}).get("status") == "clear"),
              float(gp is not None), float(native is not None)]
    missing = ~np.isfinite(x)
    median = np.asarray(model["median"])
    filled = np.where(missing, median, x)
    standardized = np.clip((filled - median) / model["scale"], -10, 10)
    z = np.r_[1., standardized, missing.astype(float)]
    return float(z @ np.asarray(model["coefficients"]))


def nearest(hypothesis, others, ephemeris, times):
    matches = [other for other in others if same_signal(hypothesis, ephemeris(other), times)]
    if not matches:
        return None
    span = float(np.ptp(times))
    p = hypothesis["period_days"]
    def distance(other):
        other_ephem = ephemeris(other)
        return (abs(other_ephem["period_days"] - p) * span / p
                + abs((other_ephem["epoch_btjd"] - hypothesis["epoch_btjd"] + p / 2) % p - p / 2))
    return min(matches, key=distance)


def decisions(native, gp, row, times):
    """Return one decision per complete native or covariance assessment."""
    fitted = [c for c in gp if c.get("joint_assessment", {}).get("state") == "fit"]
    answer = []
    for candidate in native:
        companion = nearest(candidate, fitted, lambda c: c["joint_assessment"], times)
        score = predict(companion, candidate, row)
        original = candidate.get("vetting", {}).get("status") != "concern"
        answer.append(("native", candidate, companion, score, original if score is None else score >= frozen()["threshold"]))
    for candidate in fitted:
        companion = nearest(candidate["joint_assessment"], native, lambda c: c, times)
        score = predict(candidate, companion, row)
        answer.append(("covariance", candidate, companion, score, False if score is None else score >= frozen()["threshold"]))
    return answer
