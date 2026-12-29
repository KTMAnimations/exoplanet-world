"""Independent dip diagnostics. No statistic here is a planet probability."""

from __future__ import annotations

import math

import numpy as np

from .transit_data import (
    contrast,
    depth_summary,
    event_depths,
    normalize,
    red_factor,
    select_samples,
    signal_window,
    sums,
)
from .transit_fit import event_timing, phase_time, trapezoid


def _extrema(t, y, e, epoch, period, duration, factor):
    """Scan all off-primary phases for secondaries and positive excursions."""
    blank = {
        "secondary_snr": None,
        "secondary_phase": None,
        "positive_snr": None,
        "positive_phase": None,
        "secondary_depth": None,
    }
    if not period or len(t) < 10:
        return blank
    phase = np.remainder(t - epoch, period)
    i = np.argsort(phase)
    phase = phase[i]
    start = np.arange(len(t))
    width = 0.84 * duration
    end = np.searchsorted(phase, phase + width, side="right")
    w = (np.median(e) / e[i]) ** 2
    z = np.clip((np.median(y) - y[i]) / e[i], -25.0, 25.0) * e[i]
    weights = sums(w, start, end)
    amplitude = sums(w * z, start, end)
    phase_mid = phase + 0.5 * width
    # Restrict the whole test window to unmasked phases away from primary.
    keep = (
        (end - start >= 3)
        & (phase >= 0.66 * duration)
        & (phase + width <= period - 0.66 * duration)
        & (weights < 0.5 * w.sum())
    )
    if not keep.any():
        return blank
    weights, amplitude, phase_mid = weights[keep], amplitude[keep], phase_mid[keep]
    complement = w.sum() - weights
    d = amplitude / weights - (np.dot(w, z) - amplitude) / complement
    snr = d / (np.median(e) * np.sqrt(1.0 / weights + 1.0 / complement) * factor)
    j, k = int(np.argmax(snr)), int(np.argmin(snr))
    return {
        "secondary_snr": float(snr[j]),
        "secondary_phase": float(phase_mid[j] / period),
        "secondary_depth": float(d[j]),
        "positive_snr": float(-snr[k]),
        "positive_phase": float(phase_mid[k] / period),
    }


def _harmonics(t, y, e, epoch, period, factor):
    if not period or len(t) < 12:
        return None
    phase = (2.0 * np.pi / period) * (t - epoch)
    mat = (
        np.column_stack(
            [
                np.ones_like(t),
                np.cos(phase),
                np.sin(phase),
                np.cos(2.0 * phase),
                np.sin(2.0 * phase),
            ]
        )
        / e[:, None]
    )
    try:
        fit = np.linalg.lstsq(mat, (y - 1.0) / e, rcond=None)
        if fit[2] != 5 or fit[3][0] > 1e6 * fit[3][-1]:
            return None
        cov = np.linalg.inv(mat.T @ mat)
        x = fit[0]
        return {
            "fundamental_snr": np.sqrt(x[1:3] @ np.linalg.solve(cov[1:3, 1:3], x[1:3]))
            / factor,
            "double_frequency_snr": np.sqrt(
                x[3:5] @ np.linalg.solve(cov[3:5, 3:5], x[3:5])
            )
            / factor,
        }
    except np.linalg.LinAlgError:
        return None


def _other_bands(curve, primary, signal, depth, err):
    rows = []
    for label in sorted(set(curve.band) - {primary}):
        s, _ = select_samples(curve, str(label), strict=True)
        for previous in signal.get("previous_windows", []):
            s = s.subset(~signal_window(s, previous))
        row = {"band": str(label), "usable": len(s.time), "status": "not_evaluated"}
        rows.append(row)
        mask = signal_window(s, signal)
        duration = signal["duration_hours"] / 24.0
        ingress = signal["fits"]["trapezoid"].get("ingress_fraction")
        if ingress is not None:
            profile = trapezoid(
                s.time,
                s.exposure,
                signal["epoch"],
                signal["period_days"],
                duration,
                ingress,
            )
        else:
            profile = (
                abs(phase_time(s.time, signal["epoch"], signal["period_days"]))
                < 0.42 * duration
            ).astype(float)
        inside = profile >= 0.2
        if inside.sum() < 2 or (~mask).sum() < 5:
            row["reason"] = "Insufficient in-event or baseline coverage in this filter."
            continue
        try:
            y, e, _, _ = normalize(
                s, mask, half_width=signal.get("trend_half_width_days", 1.0)
            )
        except ValueError as exc:
            row["reason"] = str(exc)
            continue
        factor, bins = red_factor(s.time, y, e, ~mask, duration)
        d, sigma = contrast(y, e, inside, ~mask, factor, profile)
        row.update(
            {
                "status": "measured",
                "points": int(inside.sum()),
                "depth": d,
                "depth_err": sigma,
                "red_noise_factor": factor if bins >= 8 else None,
                "contrast_sigma": (d - depth) / math.hypot(sigma, err),
            }
        )
    return rows


def _aliases(t, y, e, exp, events, epoch, p, duration, factor, ingress):
    if not p:
        return []
    # For two detections test integer cycle counts between the observed dips,
    # even when the preferred period places one or more cycles inside gaps.
    span = max(1, events[-1]["cycle"] - events[0]["cycle"])
    frequencies = [
        (p / 2.0, epoch),
        (p / 3.0, epoch),
        (p * 2.0, epoch),
        (p * 2.0, epoch + p),
    ]
    if len(events) == 2:
        frequencies.extend((p * span / k, epoch) for k in range(1, 13))
    if span > 5 and len(events) < 0.6 * span:
        frequencies.extend(
            (p * span / (span + offset), events[0]["epoch"])
            for offset in (-2, -1, 1, 2)
        )
    aliases = []
    seen = set()
    for candidate, origin in frequencies:
        if (
            (candidate, origin) in seen
            or candidate <= 3.5 * duration
            or math.isclose(candidate, p)
        ):
            continue
        seen.add((candidate, origin))
        members, _, _ = event_depths(
            t, y, e, exp, origin, candidate, duration, factor, ingress
        )
        if not members:
            continue
        item = depth_summary(members)
        aliases.append(
            {
                "period_days": candidate,
                "epoch": origin,
                "event_count": len(members),
                "supported_events": sum(row["snr"] > 2.5 for row in members),
                **item,
            }
        )
    return sorted(aliases, key=lambda row: row["snr"], reverse=True)


def prediction(signal, cycle):
    """Propagate cov(t0, P) with both terms of the off-diagonal covariance."""
    period = signal["period_days"]
    epoch = signal["epoch"] + period * cycle
    half = signal["duration_hours"] / 48.0
    fits = signal.get("fits", {})
    cov = fits.get("trapezoid", {}).get("timing_cov_days2")
    if cov is None:
        cov = fits.get("timing_grid", {}).get("timing_second_moment_days2")
    err = None
    if cov is not None:
        var = cov[0][0] + cycle * (2.0 * cov[0][1] + cycle * cov[1][1])
        if var > 0 and math.isfinite(var):
            err = math.sqrt(var)
    margin = half + 3.0 * (err or 0.0)
    return {
        "cycle": cycle,
        "epoch": epoch,
        "epoch_err_days": err,
        "start": epoch - margin,
        "end": epoch + margin,
        "timing_resolved": err is not None and margin < 0.5 * period,
    }


def vet(curve, signal, t, y, e, exp, events, inside, outside, factor, bins):
    p, epoch = signal["period_days"], signal["epoch"]
    duration = signal["duration_hours"] / 24.0
    shape, physical = signal["fits"]["trapezoid"], signal["fits"]["physical"]
    summary = depth_summary(events)
    even, odd = [
        depth_summary([row for row in events if row["cycle"] % 2 == parity])
        for parity in (0, 1)
    ]
    parity_sigma = None
    if even["depth"] is not None and odd["depth"] is not None:
        parity_sigma = (even["depth"] - odd["depth"]) / math.hypot(
            even["depth_err"], odd["depth_err"]
        )
    strongest = max(range(len(events)), key=lambda j: events[j]["snr"])
    rest = depth_summary(events[:strongest] + events[strongest + 1 :])
    scatter = sum(
        ((row["depth"] - summary["depth"]) / row["depth_err"]) ** 2 for row in events
    )
    extrema = _extrema(t[outside], y[outside], e[outside], epoch, p, duration, factor)
    harmonics = _harmonics(t[outside], y[outside], e[outside], epoch, p, factor)
    bands = _other_bands(
        curve, signal["band"], signal, summary["depth"], summary["depth_err"]
    )
    aliases = _aliases(
        t, y, e, exp, events, epoch, p, duration, factor, shape.get("ingress_fraction")
    )
    predicted = 1
    offsets = []
    if p:
        for event in events:
            timing = event_timing(
                t, y, e, exp, event, duration, shape.get("ingress_fraction"), factor
            )
            event["timing"] = timing
            if timing["status"] == "measured":
                offsets.append(timing["offset_minutes"])
        first = math.ceil((t[0] - epoch - 0.42 * duration) / p)
        last = math.floor((t[-1] - epoch + 0.42 * duration) / p)
        predicted = max(len(events), last - first + 1)
        first_future = math.floor((signal["baseline_end"] - epoch) / p) + 1
        signal["predictions"] = [
            prediction(signal, k) for k in range(first_future, first_future + 5)
        ]
    signal["aliases"] = aliases
    signal["vetting"] = {
        "odd_even_sigma": parity_sigma,
        "odd": odd if p else None,
        "even": even if p else None,
        "red_noise_factor": factor if bins >= 8 else None,
        "red_noise_bins": bins,
        "snr_without_strongest": rest["snr"],
        "depth_scatter_chi2": scatter if p else None,
        "depth_scatter_dof": len(events) - 1 if p else None,
        "duration_fraction": duration / p if p else None,
        "in_transit_points": int(inside.sum()),
        "events_in_span": predicted,
        "events_unmeasured": predicted - len(events),
        "events_above_3sigma": sum(ev["snr"] >= 3 for ev in events),
        "timed_events": len(offsets),
        "timing_rms_minutes": float(np.sqrt(np.mean(np.square(offsets))))
        if offsets
        else None,
        "event_depth": summary,
        "harmonics": harmonics,
        "bands": bands,
        **extrema,
    }
    flags = signal["flags"]
    if not p:
        flags.append("One dip only. No orbital period or recurrence is established.")
    elif len(events) == 2:
        flags.append(
            "Only two covered events. Test additional integer-cycle aliases before extrapolating."
        )
    if p and aliases and aliases[0]["snr"] >= 0.94 * summary["snr"]:
        flags.append("An alternative period gives comparable depth significance.")
    if p and len(events) < 0.5 * predicted:
        flags.append(
            "Fewer than half the predicted events have two central measurements."
        )
    if p and (rest["snr"] or 0.0) < 0.5 * signal["snr"]:
        flags.append("One crossing contributes most of the detected signal.")
    if p and scatter > 4.0 * (len(events) - 1):
        flags.append("Event depths vary more than their estimated errors.")
    if parity_sigma is not None and abs(parity_sigma) >= 3.5:
        flags.append(
            "Odd and even depths disagree. Check an eclipsing binary at twice this period."
        )
    if (extrema["secondary_snr"] or 0.0) >= 6.0:
        flags.append(
            "A second dimming phase is present. Check binary eclipses and other signals."
        )
    if (extrema["positive_snr"] or 0.0) >= 6.0:
        flags.append("Significant off-transit brightening or variability.")
    if harmonics and max(harmonics.values()) >= 6.0:
        flags.append("Coherent orbital or half-orbital modulation outside transit.")
    if any(abs(row.get("contrast_sigma", 0.0)) > 4.0 for row in bands):
        flags.append(
            "Filter depths disagree. Check blends, limb darkening and systematics."
        )
    if signal["depth"] > 0.04 or physical.get("radius_ratio", 0.0) > 0.2:
        flags.append("Large apparent companion or deep eclipse.")
    if shape.get("ingress_fraction", 0.0) > 0.38 or physical.get("grazing"):
        flags.append("Grazing or V-shaped eclipse is possible.")
    if shape.get("bounds_active") or physical.get("bounds_active"):
        flags.append("A fitted parameter reached its search bound.")
    if p and duration / p > 0.15:
        flags.append("Long duration relative to orbital period.")
    if factor > 1.5:
        flags.append("Elevated correlated noise on the event timescale.")
    if bins < 8:
        flags.append("Insufficient baseline bins for a red-noise estimate.")
    if not all(row["bracketed"] for row in events):
        flags.append(
            "At least one event lacks measurements on both sides of its predicted center."
        )
    if p and signal["epoch_err_days"] is None:
        flags.append(
            "Timing uncertainty is unresolved. Prediction windows omit timing margins."
        )
    if curve.time_system != "BJD_TDB":
        flags.append(
            "Times are not on BJD_TDB. Verify observer and light-travel corrections before combining seasons."
        )


def compare_periodic_variation(t, y, e, exp, signal, factor):
    """Compare a fixed dip with smooth periodic variability before transit masking."""
    p = signal["period_days"]
    if not p or len(t) < 20:
        return None
    epoch = signal["epoch"]
    ingress = signal["fits"]["trapezoid"].get("ingress_fraction", 0.06)
    shape = -trapezoid(t, exp, epoch, p, signal["duration_hours"] / 24.0, ingress)
    phase = (2.0 * np.pi / p) * (t - epoch)
    weight = 1.0 / (e * factor)
    linear = (
        np.column_stack(
            [
                np.ones(len(t)),
                np.sin(phase),
                np.cos(phase),
                np.sin(2.0 * phase),
                np.cos(2.0 * phase),
                shape,
            ]
        )
        * weight[:, None]
    )
    data = (y - 1.0) * weight
    try:
        dip, periodic, both = [
            np.linalg.lstsq(m, data, rcond=None)
            for m in (linear[:, [0, 5]], linear[:, :5], linear)
        ]
        if both[2] != 6 or both[3][0] > 1e6 * both[3][-1]:
            return None
        depth_err = np.sqrt(np.linalg.inv(linear.T @ linear)[5, 5])
        gain = dip[1][0] - periodic[1][0]
        return {
            "delta_chi2": gain,
            "delta_bic": gain - 3.0 * np.log(len(t)),
            "depth_after_harmonics": both[0][5],
            "depth_err_after_harmonics": depth_err,
            "snr_after_harmonics": both[0][5] / depth_err,
        }
    except np.linalg.LinAlgError:
        return None
