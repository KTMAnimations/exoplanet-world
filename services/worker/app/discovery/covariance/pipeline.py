"""Qualified single-sector SPOC review pass for shared Discovery searches."""

from __future__ import annotations

import logging
import time

import numpy as np

from ..catalog_policy import period_matches
from ..reports import json_numbers
from ..science import binned_fold
from ..timing_refinement import selected_candidates
from . import review
from .search import search

VERSION = "whole-native-GLS-review-v4-validation-preflight-20261025"


def bin_photons(curve):
    """Identical five-minute inverse-variance compression to the frozen harness."""
    t, y, e = (curve[key] for key in ("time", "flux", "error"))
    good = np.isfinite(t) & np.isfinite(y) & np.isfinite(e) & (e > 0)
    t, y, e = t[good], y[good], e[good]
    order = np.argsort(t, kind="stable")
    t, y, e = t[order], y[order], e[order]
    origin = float(t.min())
    groups = np.floor((t - origin) / (5 / 1440)).astype(int)
    _, inverse = np.unique(groups, return_inverse=True)
    weight = 1 / e**2
    sw = np.bincount(inverse, weights=weight)
    return (np.bincount(inverse, weights=t * weight) / sw,
            np.bincount(inverse, weights=y * weight) / sw,
            np.sqrt(1 / sw))


def qualified(curves, request):
    return bool(request.get("survey") and request.get("shared")
                and len(curves) == 1
                and curves[0].get("metadata", {}).get("pipeline") == "SPOC"
                and request.get("period_min") == .5 and request.get("period_max") == 15
                and request.get("mask_known") is False)


def synthetic_candidate(gp, rank, decision, score, known, curve):
    fit = gp["joint_assessment"]
    p, epoch, duration = fit["period_days"], fit["epoch_btjd"], fit["duration_hours"]
    times = curve["time"]
    sector = int(np.asarray(curve["sector"]).flat[0])
    matches = period_matches(p, known.get("signals", []), epoch_bjd=epoch + 2457000,
                             duration_days=duration / 24, observed_times=times + 2457000)
    depth = max(0., gp.get("depth") or fit.get("radius_ratio", 0)**2) * 1e6
    return {
        "rank": rank, "analysis_lane": None, "covariance_rank": gp["rank"],
        "period_days": p, "epoch_btjd": epoch, "epoch_bjd_tdb": epoch + 2457000,
        "duration_hours": duration, "depth_ppm": depth,
        "depth_error_ppm": depth / fit["fixed_covariance_snr"] if fit.get("fixed_covariance_snr", 0) > 0 else None,
        "snr": fit.get("fixed_covariance_snr"), "search_snr": gp.get("snr"),
        "odd_even_sigma": fit.get("events", {}).get("odd_even_sigma_full_covariance"),
        "secondary_sigma": (fit.get("other_phases", {}).get("max_other_phase") or {}).get("snr_conditional_primary"),
        "transits": fit.get("events", {}).get("events", 0),
        "matches": matches, "sectors": [{"sector": sector, "depth_ppm": depth,
                                         "error_ppm": depth / fit["fixed_covariance_snr"] if fit.get("fixed_covariance_snr", 0) > 0 else None}],
        "events": [], "flags": [],
        "folded": binned_fold(curve["time"], curve["flux"], curve["error"], p, epoch, duration / 24),
        "figures": [], "joint_assessment": fit,
        "vetting": {"status": "not_evaluated", "reason": "Covariance physical fit; LEO flux checks have not been run on this timing hypothesis.",
                    "pixel_status": "not_evaluated", "validation_status": "not_evaluated"},
        "covariance_review": {"version": VERSION, "alert": bool(decision), "score": score,
                              "threshold": review.frozen()["threshold"], "origin": "covariance",
                              "model_sha256": review.frozen()["model_sha256"],
                              "score_meaning": "Uncalibrated review logit, not a planet probability"},
    }


def apply(result, curves, request):
    """Add frozen decisions without mutating native detection or LEO evidence."""
    if not qualified(curves, request):
        result["covariance_review"] = {"state": "out_of_domain", "version": VERSION,
                                         "reason": "Frozen policy was validated on one SPOC sector, 0.5–15 days"}
        return
    curve = curves[0]
    start = time.process_time()
    try:
        t, y, e = bin_photons(curve)
        gp = search(t, y, e, result.get("star", {}),
                    {"period_min": request["period_min"], "period_max": request["period_max"]})
        native = selected_candidates(result.get("candidates", []))
        decisions = review.decisions(native, gp["candidates"], gp, curve["time"])
        new = []
        native_updates = []
        next_rank = int(max((c["rank"] for c in result.get("candidates", [])), default=0)) + 1
        for origin, candidate, companion, score, decision in decisions:
            if origin == "native":
                native_updates.append((candidate, {
                    "version": VERSION, "alert": bool(decision), "score": score,
                    "threshold": review.frozen()["threshold"], "origin": "native",
                    "associated_covariance_rank": companion["rank"] if companion else None,
                    "model_sha256": review.frozen()["model_sha256"],
                    "score_meaning": "Uncalibrated review logit, not a planet probability",
                }))
            else:
                new.append(synthetic_candidate(candidate, next_rank, decision, score,
                                               result.get("known", {}), curve))
                next_rank += 1
        metadata = json_numbers({
            "state": "complete", "version": VERSION, "model_sha256": review.frozen()["model_sha256"],
            "threshold": review.frozen()["threshold"], "scope": "Single-sector SPOC review alerts; native and LEO evidence retained",
            "noise_fit": gp["noise_fit"], "precision_preparation": gp["precision_preparation"],
            "stages": gp["stages"], "native_hypotheses": len(native),
            "covariance_hypotheses": len(new), "cpu_seconds": time.process_time() - start,
        })
        for candidate, annotation in native_updates:
            candidate["covariance_review"] = annotation
        result["candidates"].extend(new)
        result["covariance_review"] = metadata
    except Exception as exc:
        logging.exception("Covariance review unavailable for TIC %s", result.get("tic"))
        result["covariance_review"] = {"state": "unavailable", "version": VERSION,
                                         "reason": type(exc).__name__ + ": " + str(exc),
                                         "fallback": "Original native review",
                                         "cpu_seconds": time.process_time() - start}
