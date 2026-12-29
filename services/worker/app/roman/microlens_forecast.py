"""Test frozen microlensing photometry against strictly later observations."""

from __future__ import annotations

import numpy as np

from .lensing import model_flux
from .models import LightCurve, json_safe


def _statistics(flux, error, model, baseline):
    residual = (flux - model) / error
    chi2 = np.dot(residual, residual)
    stats = {
        "points": len(residual),
        "chi2": chi2,
        # No parameters were fit on these samples.
        "reduced_chi2": chi2 / len(residual),
        "median_residual_sigma": np.median(residual),
        "largest_abs_residual_sigma": np.max(np.abs(residual)),
        "expected_snr": None,
        "chi2_baseline": None,
        "delta_chi2_vs_baseline": None,
    }
    if baseline is not None:
        expected = (model - baseline) / error
        null = (flux - baseline) / error
        stats["expected_snr"] = np.linalg.norm(expected)
        stats["chi2_baseline"] = np.dot(null, null)
        stats["delta_chi2_vs_baseline"] = stats["chi2_baseline"] - chi2
    return stats


def check_lens_prediction(curve: LightCurve, signal: dict, *, model="single") -> dict:
    """Score later data without changing the original trajectory or photometry.

    Inputs must share a source, time standard, photometric scale and passbands.
    Evaluate sparse updates, including one exposure. Return an explicit reason
    when a comparison is unavailable. No measurements are extrapolated into
    missing filters, no extra scatter is estimated from the test set, and no
    fit performed on a later revision enters this test.
    """
    result = {
        "status": "unavailable",
        "model": model,
        "source_id": curve.source_id,
        "time_system": curve.time_system,
        "points": 0,
        "flags": [],
        "baseline_end": signal.get("baseline_end"),
        "bands": {},
        "chi2": None,
        "reduced_chi2": None,
        "delta_chi2_vs_baseline": None,
    }

    def stop(reason, status="unavailable"):
        return json_safe({**result, "status": status, "reason": reason})

    if signal.get("kind") not in ("short_lens", "microlensing"):
        return stop("A frozen lensing signal is required.")
    if curve.source_id != signal.get("source_id"):
        return stop("The source differs from the frozen signal.")
    if curve.time_system != signal.get("time_system"):
        return stop("The new and frozen epochs have different time standards.")
    end = signal.get("baseline_end")
    if end is None or not np.isfinite(end):
        return stop("The frozen model has no recorded training cutoff.")
    if model == "single":
        params = signal.get("single_lens")
    elif model == "binary":
        params = signal.get("binary_lens", {}).get("best")
    elif model == "parallax":
        params = signal.get("alternatives", {}).get("parallax")
    else:
        raise ValueError("Choose single, binary or parallax for a frozen lens test.")
    if not params or params.get("status") != "fitted":
        return stop("The requested model has no frozen fit.")
    flags = result["flags"]
    vet = signal.get("vetting") or {}
    if model == "single" and (
        vet.get("weak_geometry") or vet.get("status") == "unresolved_variability"
    ):
        flags.append(
            "The original timescale is unconstrained. This tests one trial trajectory only."
        )
    # The file reader calls an unspecified linear scale "arbitrary".
    frozen_unit = signal.get("flux_unit") or "arbitrary"
    current_unit = curve.metadata.get("flux_unit") or "arbitrary"
    if frozen_unit != current_unit:
        return stop("The photometric units differ or are missing from one data set.")
    if signal.get("flux_kind") == "difference":
        if curve.flux_kind != "difference" or curve.reference_flux is not None:
            return stop("Signed flux requires the original difference reference.")
        flags.append(
            "Verify that the two difference series use the same reference image."
        )
        flux = curve.flux
    else:
        if curve.flux_kind == "difference" and curve.reference_flux is None:
            return stop("A direct-flux prediction requires reference fluxes.")
        flux = curve.direct_flux
    if frozen_unit == "arbitrary":
        flags.append("Verify that the flux zero point and normalization are unchanged.")
    later = curve.time > end
    usable = later & curve.valid & np.isfinite(flux)
    known = np.isin(curve.band, list(params["bands"]))
    result.update(
        {
            "new_points": int(later.sum()),
            "invalid_or_flagged": int((later & ~usable).sum()),
            "unknown_band_points": int((usable & ~known).sum()),
        }
    )
    if not later.any():
        return stop("No observations later than the frozen cutoff.", "no_new_data")
    if not (usable & known).any():
        return stop("No later usable measurements in a fitted band.", "no_usable_data")
    rows = []
    for band in params["bands"]:
        ix = np.flatnonzero(usable & (curve.band == band))
        if ix.size:
            ix = ix[np.lexsort((curve.error[ix], curve.time[ix]))]
            rows.append(ix[np.r_[True, np.diff(curve.time[ix]) != 0]])
    ix = np.sort(np.concatenate(rows))
    result["duplicate_points"] = int(np.count_nonzero(usable & known) - len(ix))
    t, bands, measurements = curve.time[ix], curve.band[ix], flux[ix]
    err = curve.error[ix].copy()
    baseline = np.empty_like(err)
    for band, values in params["bands"].items():
        mask = bands == band
        err[mask] *= signal.get("error_scale", {}).get(band, 1.0)
        baseline[mask] = values["baseline_flux"]
    kwargs = {}
    try:
        if model == "parallax":
            from .lens_parallax import observer_positions

            kwargs["observer_km"] = observer_positions(curve, ix)
        predicted = model_flux(
            signal, t, bands, curve.exposure_s[ix], model=model, **kwargs
        )
    except (ValueError, ImportError, RuntimeError, ArithmeticError, OSError):
        return stop("The frozen lens model cannot be evaluated on these observations.")
    if not np.isfinite(predicted).all():
        return stop("The frozen model gave nonfinite flux.")
    invalid_baseline = signal["flux_kind"] == "direct" and np.any(baseline <= 0)
    if invalid_baseline:
        flags.append(
            "The frozen baseline is nonpositive. A baseline comparison is unavailable."
        )
    if signal.get("vetting", {}).get("status") == "unresolved_variability":
        flags.append(
            "The frozen light curve did not distinguish lensing from other variability."
        )
    result.update(
        _statistics(
            measurements, err, predicted, None if invalid_baseline else baseline
        )
    )
    for band in np.unique(bands):
        here = bands == band
        base = baseline[here]
        if signal["flux_kind"] == "direct" and np.any(base <= 0):
            base = None
        result["bands"][str(band)] = _statistics(
            measurements[here],
            err[here],
            predicted[here],
            base,
        )
    if len(ix) < 3:
        flags.append("Fewer than three independent later measurements.")
    if result["reduced_chi2"] > 3:
        flags.append(
            "Later fluxes disagree with the frozen model at the quoted errors."
        )
    flags.append(
        "Residuals use fixed parameters. Prediction uncertainty and correlated noise are excluded."
    )
    result.update(
        {
            "status": "evaluated",
            "first_epoch": t.min(),
            "last_epoch": t.max(),
            "predicted_epoch": params["epoch"],
            "samples_after_peak": int(np.sum(t > params["epoch"])),
            "predicted_flux_range": [predicted.min(), predicted.max()],
        }
    )
    return json_safe(result)
