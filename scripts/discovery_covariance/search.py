"""Offline five-minute covariance search; unused by production workers.

The single-event fold proposes100 separated periods, then joint covariance
rescoring retains six hypotheses. The diagnostic rule is experimental and
never changes the application's native vetting or review policy.
"""

import time
import numpy as np
from astropy.timeseries import LombScargle
from .noise import fit_noise
from .precision import SemiseparableGLS, direct
from .folding import fold_periods
from .vetting import JointLikelihood


def search(t, y, e, star, options):
    origin = float(t.min())
    t = t - origin
    y = y - 1
    stages = {}
    start = time.process_time()
    wall = time.monotonic()
    st = time.process_time()
    ls = LombScargle(t, y, e)
    frequency, power = ls.autopower(
        minimum_frequency=1 / 20, maximum_frequency=1 / 0.1, samples_per_peak=5
    )
    p0 = float(1 / frequency[np.argmax(power)])
    stages["blind_rotation_cpu"] = time.process_time() - st
    gp, noise = fit_noise(t, y, e, p0, "rotation")
    stages["noise_fit_cpu"] = noise["cpu_seconds"]
    st = time.process_time()
    engine = SemiseparableGLS(gp, y, t)
    stages["precision_prefix_cpu"] = time.process_time() - st
    rng = np.random.default_rng(92375)
    qualification_error = 0.0
    for _ in range(3):
        edges = np.sort(rng.choice(np.arange(len(t) + 1), 6, replace=False))
        lo, hi = edges[::2], edges[1::2]
        check = engine.union(lo, hi)
        native = direct(gp, y, lo, hi)
        np.testing.assert_allclose(
            [check["numerator"], check["denominator"]], native, rtol=1e-6, atol=1e-3
        )
        qualification_error = max(
            qualification_error, abs(check["denominator"] / native[1] - 1)
        )
    engine.preparation["actual_noise_native_qualification_max_relative_error"] = (
        qualification_error
    )
    dt = 5 / 1440
    epochs = np.arange(0, t.max() + dt * 0.25, dt)
    durations = np.array([0.5, 1, 2, 3, 4.5, 6, 8, 12]) / 24
    qs = np.zeros((len(durations), len(epochs)))
    ds = np.zeros_like(qs)
    st = time.process_time()
    for j, d in enumerate(durations):
        lo = np.searchsorted(t, epochs - d / 2)
        hi = np.searchsorted(t, epochs + d / 2)
        num, den = engine.events(lo, hi)
        good = (hi - lo >= 2) & np.isfinite(num) & np.isfinite(den) & (den > 0)
        qs[j, good] = num[good]
        ds[j, good] = den[good]
    stages["single_event_bank_cpu"] = time.process_time() - st
    periods = []
    low = options["period_min"]
    span = np.ptp(t)
    while low < options["period_max"]:
        high = min(options["period_max"], 2 * low)
        df = (0.5 / 24) / (span * high)
        count = int(np.ceil((1 / low - 1 / high) / df)) + 1
        periods.extend(1 / np.linspace(1 / high, 1 / low, count))
        low = high
    periods = np.unique(periods)
    st = time.process_time()
    snrs, pars = fold_periods(periods, qs, ds, dt, durations)
    stages["fold_cpu"] = time.process_time() - st
    st = time.process_time()
    chosen = []
    for ix in np.argsort(snrs, kind="stable")[::-1]:
        period = float(periods[ix])
        ep, dur, count = pars[ix]
        if any(
            abs(period - c["period_days"]) * span / period < dur * 0.5 for c in chosen
        ):
            continue
        centers = ep + np.arange(-1, int(span / period) + 2) * period
        lo = np.searchsorted(t, centers - dur / 2)
        hi = np.searchsorted(t, centers + dur / 2)
        good = hi - lo >= 2
        s = engine.union(lo[good], hi[good])
        chosen.append(
            {
                "period_days": period,
                "epoch_btjd": float(ep + origin),
                "duration_hours": float(dur * 24),
                "covered_events": int(good.sum()),
                "approximate_fold_snr": float(snrs[ix]),
                **s,
            }
        )
        if len(chosen) >= 100:
            break
    chosen.sort(key=lambda r: r["snr"] if r["snr"] is not None else -1, reverse=True)
    stages["exact_periodic_rescore_cpu"] = time.process_time() - st
    joint = JointLikelihood(t, y, gp, engine)
    joint.origin = origin
    joint.exposure_days = 5 / 1440
    st = time.process_time()
    candidates = []
    for rank, seed in enumerate(chosen[:6], 1):
        fit, m = joint.fit_planet(seed, star)
        if m is not None:
            try:
                fit["events"] = joint.event_tests(m, fit)
            except (ValueError, np.linalg.LinAlgError, FloatingPointError) as exc:
                fit["events"] = {"state": "unavailable", "reason": str(exc)}
            fit["other_phases"] = joint.phase_tests(m, fit)
            if all(
                np.isfinite(v)
                for v in [
                    fit["period_days"],
                    fit["duration_hours"],
                    fit["planet_radius_earth"],
                ]
            ):
                from app.discovery.reports import stellar_inputs

                si = stellar_inputs(star)
                axis = (
                    (
                        6.67430e-11
                        * star["mass"]
                        * 1.988409870698051e30
                        * (fit["period_days"] * 86400) ** 2
                        / (4 * np.pi**2)
                    )
                    ** (1 / 3)
                    / (star["radius"] * 6.957e8)
                    if si
                    else None
                )
                fit["density_ratio_to_catalogue_point"] = (
                    (fit["a_over_rstar"] / axis) ** 3 if axis else None
                )
        candidates.append({**seed, "rank": rank, "joint_assessment": fit})
    stages["joint_vetting_cpu"] = time.process_time() - st
    return {
        "candidates": candidates,
        "debug_top100": chosen,
        "noise_fit": noise,
        "blind_rotation_period": p0,
        "trial_periods": len(periods),
        "compressed_cadences": len(t),
        "precision_preparation": engine.preparation,
        "stages": stages,
        "scientific_cpu_seconds": time.process_time() - start,
        "scientific_wall_seconds": time.monotonic() - wall,
    }


def policy(c):
    a = c.get("joint_assessment", {})
    ev = a.get("events", {})
    sec = a.get("other_phases", {}).get("max_other_phase") or {}
    if (
        a.get("state") != "fit"
        or not a.get("optimizer_success")
        or ev.get("state") != "evaluated"
    ):
        return False
    vals = [
        a.get("fixed_covariance_snr"),
        a.get("delta_bic_null_minus_planet"),
        a.get("amplitude_scale_check"),
        ev.get("event_consistency_p_conditional_fixed_covariance"),
        ev.get("odd_even_sigma_full_covariance"),
        a.get("planet_radius_earth"),
    ]
    if any(v is None or not np.isfinite(v) for v in vals):
        return False
    return bool(
        vals[0] >= 8
        and vals[1] >= 10
        and 0.8 <= vals[2] <= 1.2
        and ev["events"] >= 2
        and vals[3] >= 0.001
        and vals[4] < 5
        and vals[5] <= 22
        and not (
            sec.get("snr_conditional_primary", 0) >= 5
            and sec.get("depth_fraction_of_primary", 0) > 0.1
        )
    )
