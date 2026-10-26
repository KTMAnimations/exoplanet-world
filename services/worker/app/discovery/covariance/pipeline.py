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
from .policy import VERSION, needs_repair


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


def reference_scope(result, curves, request):
    """Apply the frozen one-sector policy to its actual reference photons.

    Downloading supplemental sectors does not make the preserved reference
    experiment out of domain. Multi-sector native assessments remain outside
    this model; they must never supply favourable features to a reference fit.
    """
    references = result.get("reference_covered_sectors", request.get("sectors", []))
    expanded = len(curves) > 1 or len(result.get("products", [])) > 1
    if expanded:
        if len(references) != 1:
            return None
        curves = [c for c in curves if int(np.asarray(c["sector"]).flat[0]) == references[0]]
        baseline = result.get("analysis_lanes", {}).get("baseline", {})
        if set(baseline.get("covered_sectors", [])) != set(references):
            return None
    if not qualified(curves, request):
        return None
    native = selected_candidates([c for c in result.get("candidates", [])
                                  if c.get('covariance_review', {}).get('origin') != 'covariance'
                                  and (not expanded or c.get("analysis_lane") == "baseline")])
    return curves[0], native, expanded


def annotate_event_groups(assessments, times):
    """Record observed sequence identity after all frozen decisions are made."""
    from ..science import same_signal
    groups = []
    def usable(candidate):
        values = [candidate.get(k) for k in ('period_days', 'epoch_btjd', 'duration_hours')]
        return (all(isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v) for v in values)
                and values[0] > 0 and values[2] > 0)
    for candidate, annotation in assessments:
        group = next((g for g in groups if usable(candidate) and usable(g[0][0])
                      and same_signal(g[0][0], candidate, times)), None)
        if group is None:
            groups.append([(candidate, annotation)])
        else:
            group.append((candidate, annotation))
    for group in groups:
        ranks = sorted(c['rank'] for c, _annotation in group)
        for _candidate, annotation in group:
            annotation.update(event_group_rank=ranks[0], event_group_ranks=ranks)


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
    scope = reference_scope(result, curves, request)
    if scope is None:
        result["covariance_review"] = {"state": "out_of_domain", "version": VERSION,
                                         "reason": "Frozen policy was validated on one SPOC sector, 0.5–15 days"}
        return
    curve, native, expanded = scope
    start = time.process_time()
    try:
        t, y, e = bin_photons(curve)
        gp = search(t, y, e, result.get("star", {}),
                    {"period_min": request["period_min"], "period_max": request["period_max"]})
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
                    "source_sectors": [int(np.asarray(curve["sector"]).flat[0])],
                    "decision_basis": "native_fallback" if score is None else "frozen_model",
                    "score_meaning": "Uncalibrated review logit, not a planet probability",
                }))
            else:
                new.append(synthetic_candidate(candidate, next_rank, decision, score,
                                               result.get("known", {}), curve))
                new[-1]["covariance_review"].update(
                    source_sectors=[int(np.asarray(curve["sector"]).flat[0])],
                    photometry_lane="baseline" if expanded else None)
                next_rank += 1
        metadata = json_numbers({
            "state": "complete", "version": VERSION, "model_sha256": review.frozen()["model_sha256"],
            "threshold": review.frozen()["threshold"], "scope": "Single-sector SPOC reference review alerts; supplemental native assessments excluded from this model",
            "source_sectors": [int(np.asarray(curve["sector"]).flat[0])],
            "supplemental_sectors_present": expanded,
            "noise_fit": gp["noise_fit"], "precision_preparation": gp["precision_preparation"],
            "stages": gp["stages"], "native_hypotheses": len(native),
            "covariance_hypotheses": len(new), "cpu_seconds": time.process_time() - start,
        })
        annotate_event_groups(native_updates + [(c, c['covariance_review']) for c in new], curve['time'])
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


def apply_saved(directory, result, request):
    """Review retained reference data, restoring one hash-pinned FITS if needed.

    Corrected normalized flux is lossless in the saved table; its original error
    scale is recovered from the separately retained detrended flux. Record that
    reconstruction and the exact table hash rather than claiming a new exposure.
    """
    import hashlib
    from ..cadence import read_table, write_table
    path = directory / f"curve-{result['tic']}-baseline.npz"
    if not path.exists():
        path = path.with_suffix('.csv')
    references = result.get('reference_covered_sectors', [])
    if len(references) != 1:
        raise ValueError('A frozen reference review requires exactly one reference sector')
    product = next(p for p in result['products'] if p['sector'] == references[0])
    restored, original_curve = None, None
    if not path.exists():
        # Disposable cadence caches can expire while durable findings remain.
        # Restore only this exact, hash-pinned public exposure; rebuilding every
        # supplemental BLS search is unnecessary for a one-sector review.
        from ..archive import download_product
        from ..science import load_curve, candidate_mask, detrend, search_cadences
        pinned = product.get('sha256', '')
        if len(pinned) != 64 or any(c not in '0123456789abcdef' for c in pinned):
            raise ValueError('The original reference FITS hash is unavailable')
        selected = {'sequence_number': product['sector'], 'provenance_name': product['pipeline'],
                    'dataURL': product['uri'], 'obsid': product['obsid'], 'target_name': result['tic']}
        fits_path = download_product(selected)
        if hashlib.sha256(fits_path.read_bytes()).hexdigest() != pinned:
            raise ValueError('Reference archive bytes differ from the original exposure')
        curve = load_curve(fits_path, selected, result['tic'])
        original_curve = curve
        originals = [c for c in result['candidates'] if c.get('analysis_lane') == 'baseline' and not c.get('timing_refinement')]
        mask = candidate_mask(curve['time'], originals)
        trend = detrend(curve['time'], curve['flux'], curve['sector'], request.get('trend_days', 2.), mask)
        columns = ['time_btjd', 'raw_normalized', 'corrected_normalized', 'detrended_normalized', 'flux_error', 'sector', 'included_in_search']
        rows = np.column_stack([curve['time'], curve['raw'], curve['flux'], curve['flux'] / trend,
                                curve['error'] / trend, curve['sector'], search_cadences(curve['flux'] / trend)])
        path = directory / f"curve-{result['tic']}-covariance.npz"
        write_table(path, columns, rows, {'reference_product': product, 'restored_from_original_fits': True,
                                         'detrend_masks': 'Original reference detections; no new BLS search'})
        restored = {'uri': product['uri'], 'sha256': pinned, 'bytes': fits_path.stat().st_size,
                    'new_observations': False}
    data = read_table(path)
    required = {'time_btjd', 'corrected_normalized', 'detrended_normalized', 'flux_error', 'sector'}
    if not required.issubset(data.dtype.names or ()):
        raise ValueError('Retained reference table lacks the original flux/error scale')
    labels = np.unique(data['sector']).astype(int)
    if len(labels) != 1 or list(labels) != result.get('reference_covered_sectors'):
        raise ValueError('Retained reference photons do not match the declared sector')
    trend = data['corrected_normalized'] / data['detrended_normalized']
    curve = {'time': data['time_btjd'], 'flux': data['corrected_normalized'],
             'error': data['flux_error'] * trend, 'sector': data['sector'], 'metadata': product}
    if original_curve is not None:
        curve = original_curve
    # Retain a dedicated, explicitly scoped table for new hypotheses even if
    # the parent's unrelated supplemental-detail cache has expired.
    dedicated = directory / f"curve-{result['tic']}-covariance.npz"
    if path != dedicated:
        columns = list(data.dtype.names)
        write_table(dedicated, columns, np.column_stack([data[k] for k in columns]),
                    {'reference_input': path.name, 'reference_sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    original_ranks = {c['rank'] for c in result.get('candidates', [])}
    apply(result, [curve], request)
    for candidate in result.get('candidates', []):
        if candidate['rank'] not in original_ranks:
            candidate['covariance_review']['photometry_file'] = dedicated.name
    result['covariance_review']['retained_input'] = {
        'file': path.name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
        'error_scale': ('Original FITS decoder, without error-scale reconstruction' if restored else
                        'Saved detrended error multiplied by corrected/detrended normalized flux'),
        'new_observations': False, 'archive_restoration': restored,
        'hypothesis_photometry_file': dedicated.name}
