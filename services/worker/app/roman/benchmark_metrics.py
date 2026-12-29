"""Truth-window and ephemeris tests independent of measured signal strength."""

from __future__ import annotations

import math

import numpy as np

from .models import LightCurve

PERIOD_TOLERANCE = 0.001
ALIASES = ((1, 2), (2, 1), (1, 3), (3, 1), (2, 3), (3, 2))


def coverage(curve: LightCurve, truth: dict, preferred_band: str = "F146") -> dict:
    valid = curve.valid
    if curve.reference_flux is not None and curve.flux_kind == "difference":
        valid &= np.isfinite(curve.reference_flux)
    info = {
        "observations": len(curve.time),
        "valid": int(valid.sum()),
        "unique_times": len(np.unique(curve.time[valid])),
    }
    if truth["family"] not in ("transit", "lens"):
        return info
    dt = truth["duration_hours"] / 48
    if truth["family"] == "transit":
        bands, n = np.unique(curve.band[valid], return_counts=True)
        counts = dict(zip(bands, n))
        if not counts:
            info.update(covered=False, event_count=0)
            return info
        most = max(counts, key=counts.get)
        band = (
            preferred_band
            if counts.get(preferred_band, 0) >= min(counts[most], 20)
            else most
        )
        times = np.unique(curve.time[valid & (curve.band == band)])
        offset = times - truth["epoch"]
        cycles = np.rint(offset / truth["period_days"])
        in_event = np.abs(offset - cycles * truth["period_days"]) <= dt
        observed, count = np.unique(cycles[in_event], return_counts=True)
        resolved = observed[count >= 3]
        info.update(
            band=band,
            in_event=int(in_event.sum()),
            event_count=len(resolved),
            resolved_cycles=resolved.astype(int).tolist(),
            partial_events=len(observed) - len(resolved),
            covered=len(resolved) >= 3,
            first_cycle=int(resolved[0]) if len(resolved) else None,
            last_cycle=int(resolved[-1]) if len(resolved) else None,
        )
    else:
        times = np.unique(curve.time[valid])
        dt_peak = times - truth["epoch"]
        peak = int(np.sum(np.abs(dt_peak) <= dt))
        before, after = int(np.sum(dt_peak < -dt)), int(np.sum(dt_peak > dt))
        info.update(
            in_event=peak,
            before=before,
            after=after,
            covered=min(peak, before, after) >= 3,
        )
        if feature := truth.get("anomaly"):
            n = int(
                np.sum(
                    np.abs(times - feature["epoch"]) <= feature["duration_hours"] / 48
                )
            )
            info.update(anomaly_points=n, anomaly_covered=n >= 3)
    return info


def _transit_match(truth, window, signals):
    p, t0 = truth["period_days"], truth["epoch"]
    width = truth["duration_hours"] / 48
    first, last = window.get("first_cycle"), window.get("last_cycle")
    if first is None:
        return {"class": "uncovered"}
    results = []
    for i, s in enumerate(signals):
        t = s.get("epoch")
        if t is None:
            continue
        if s["kind"] == "single_dip":
            shift = round((t - t0) / p)
            if shift in window["resolved_cycles"] and abs(t - t0 - shift * p) <= width:
                results.append((4, {"class": "single_event", "signal_index": i}))
            continue
        if s["kind"] != "transit" or not s.get("period_days"):
            continue
        measured = s["period_days"]
        for m, n in ((1, 1), *ALIASES):
            rel = measured / (p * m / n) - 1
            if not math.isfinite(rel) or abs(rel) > PERIOD_TOLERANCE:
                continue
            # Compare a single phase registration over the full covered baseline.
            # For a harmonic m/n the epochs can differ by multiples of p/n.
            trial_p = measured * n / m
            dt = (t - t0) - round((t - t0) * n / trial_p) * trial_p / n
            drift = max(abs(dt + cycle * (trial_p - p)) for cycle in (first, last))
            metrics = {
                "signal_index": i,
                "period_relative_error": rel,
                "epoch_error_hours": dt * 24,
                "max_drift_hours": drift * 24,
                "ratio": [m, n],
            }
            if drift > width:
                results.append((3, {**metrics, "class": "period_only"}))
            elif m != n:
                results.append((2, {**metrics, "class": "alias"}))
            else:
                if s.get("depth") is not None:
                    metrics["depth_relative_error"] = s["depth"] / truth["depth"] - 1
                if (s.get("period_err_days") or 0) > 0:
                    metrics["period_z"] = (measured - p) / s["period_err_days"]
                if (s.get("epoch_err_days") or 0) > 0:
                    # Compare at the reported cycle to avoid a hidden covariance term.
                    delta_epoch = (t - t0) - round((t - t0) / p) * p
                    metrics["epoch_z"] = delta_epoch / s["epoch_err_days"]
                secure = window["covered"] and (s.get("event_count") or 0) >= 3
                results.append(
                    (
                        0 if secure else 1,
                        {**metrics, "class": "strict" if secure else "few_events"},
                    )
                )
            break
    if results:
        return min(results, key=lambda item: item[0])[1]
    return {"class": "miss"}


def _lens_match(truth, signals):
    matched = []
    for i, s in enumerate(signals):
        if s["kind"] not in ("microlensing", "short_lens") or s.get("epoch") is None:
            continue
        width_ratio = (s.get("duration_hours") or 0) / truth["duration_hours"]
        dt = (s["epoch"] - truth["epoch"]) * 24
        if (
            not math.isfinite(dt)
            or abs(dt) > truth["duration_hours"] / 2
            or not 0.25 <= width_ratio <= 4
        ):
            continue
        result = {
            "class": "strict",
            "signal_index": i,
            "vetting_status": s.get("vetting_status"),
            "epoch_error_hours": dt,
            "width_ratio": width_ratio,
        }
        if s.get("t_e_days"):
            result["t_e_relative_error"] = s["t_e_days"] / truth["t_e_days"] - 1
        for key in (
            "timescale_status",
            "factor_three_degenerate",
            "factor_three_delta_chi2",
            "local_baseline_points",
        ):
            if key in s:
                result[key] = s[key]
        if (
            "short" in truth
            and s.get("vetting_status") in ("candidate", "partial")
            and s.get("timescale_status") == "provisional"
        ):
            result["timescale_class_match"] = (s["kind"] == "short_lens") == truth[
                "short"
            ]
        if (s.get("epoch_err_days") or 0) > 0:
            result["epoch_z"] = dt / (24 * s["epoch_err_days"])
        if feature := truth.get("anomaly"):
            offsets = [
                (a["epoch"] - feature["epoch"]) * 24
                for a in s.get("anomalies", [])
                if a.get("epoch") is not None and a.get("sign") == feature["sign"]
            ]
            best = min(offsets, key=abs) if offsets else None
            result["anomaly_offset_hours"] = best
            result["anomaly_match"] = (
                best is not None and abs(best) <= feature["duration_hours"] / 2
            )
        matched.append(result)
    return min(
        matched, key=lambda a: abs(a["epoch_error_hours"]), default={"class": "miss"}
    )


def match(truth: dict, window: dict, signals: list[dict]) -> dict:
    """Find the best single returned signal without pooling unrelated candidates."""
    if truth["family"] == "transit":
        return _transit_match(truth, window, signals)
    if truth["family"] == "lens":
        return _lens_match(truth, signals)
    return {"class": "alert" if signals else "quiet"}


def _rate(rows, predicate, intervals):
    """Wilson score limits, without continuity correction. Null means no estimate."""
    n = len(rows)
    count = sum(bool(predicate(r)) for r in rows)
    p = count / n if n else None
    interval = None
    if n and intervals:
        z = 1.959963984540054
        denom = 1 + z**2 / n
        center = (p + z**2 / (2 * n)) / denom
        half = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / denom
        interval = [
            0.0 if not count else center - half,
            1.0 if count == n else center + half,
        ]
    return {"count": count, "total": n, "rate": p, "ci95": interval}


def summarize(cases: list[dict], synthetic: bool) -> dict:
    """Keep incompleteness, sample coverage, false alarms and aliases separate."""
    ok = [r for r in cases if r["status"] == "ok"]
    transit = [r for r in ok if r["truth"]["family"] == "transit"]
    lenses = [r for r in ok if r["truth"]["family"] == "lens"]
    binary = [r for r in lenses if "anomaly" in r["truth"]]
    controls = [r for r in ok if r["truth"]["family"] == "control"]
    impostors = [r for r in ok if r["truth"]["family"] == "impostor"]

    def rate(rows, test):
        return _rate(rows, test, synthetic)

    def recovered(r):
        return r["match"]["class"] == "strict" and not r.get("confounded")

    def anomaly(r):
        return recovered(r) and r["match"].get("anomaly_match")

    def flagged(r):
        return bool(r["signals"])

    def within_sigma(rows, key):
        measured = [r for r in rows if recovered(r) and key in r["match"]]
        return rate(measured, lambda r: abs(r["match"][key]) <= 1)

    def by_strength(rows):
        bins = ((0, 5), (5, 10), (10, 20), (20, 100), (100, None))
        grouped = []
        for lo, hi in bins:
            members = [
                r
                for r in rows
                if lo <= r["truth"]["centered_white_snr"] < (hi or math.inf)
            ]
            grouped.append(
                {"min_inclusive": lo, "max_exclusive": hi, **rate(members, recovered)}
            )
        return grouped

    by_scenario = {}
    for scenario in dict.fromkeys(r["scenario"] for r in cases):
        planned = [r for r in cases if r["scenario"] == scenario]
        group = [r for r in planned if r["status"] == "ok"]
        by_scenario[scenario] = {
            "planned": len(planned),
            "alerts": rate(group, flagged),
            "recovery": rate(
                [r for r in group if r["truth"]["family"] in ("transit", "lens")],
                recovered,
            ),
        }
    levels = [(0, 0.002), (0.002, 0.005), (0.005, 1)]
    matched_lenses = [r for r in lenses if recovered(r)]
    supported_lenses = [
        r
        for r in matched_lenses
        if r["match"].get("vetting_status") in ("candidate", "partial")
    ]
    search_s = sum(r["search_seconds"] for r in ok)
    returned = sum(len(r["signals"]) for r in ok)
    return {
        "planned": len(cases),
        "completed": len(ok),
        "trial_completion": _rate(cases, lambda r: r["status"] == "ok", False),
        "unavailable": len(cases) - len(ok),
        "confounded": sum(bool(r.get("confounded")) for r in ok),
        "transit_recovery": rate(transit, recovered),
        "transit_recovery_by_centered_snr": by_strength(transit),
        "covered_transit_recovery": rate(
            [r for r in transit if r["coverage"]["covered"]], recovered
        ),
        "transit_aliases": rate(transit, lambda r: r["match"]["class"] == "alias"),
        "single_event_matches": rate(
            transit, lambda r: r["match"]["class"] == "single_event"
        ),
        "two_or_fewer_event_matches": rate(
            transit, lambda r: r["match"]["class"] == "few_events"
        ),
        "period_only_matches": rate(
            transit, lambda r: r["match"]["class"] == "period_only"
        ),
        "transit_alerts_on_lenses": rate(
            lenses,
            lambda r: any(s["kind"] in ("transit", "single_dip") for s in r["signals"]),
        ),
        "lens_alerts_on_transits": rate(
            transit,
            lambda r: any(
                s["kind"] in ("microlensing", "short_lens") for s in r["signals"]
            ),
        ),
        "within_reported_one_sigma": {
            "transit_period": within_sigma(transit, "period_z"),
            "transit_epoch": within_sigma(transit, "epoch_z"),
            "single_lens_epoch": within_sigma(
                [r for r in lenses if "anomaly" not in r["truth"]], "epoch_z"
            ),
            "anomalous_lens_epoch": within_sigma(binary, "epoch_z"),
        },
        "transit_recovery_by_depth": [
            {
                "min_inclusive": low,
                "max_exclusive": high,
                **rate(
                    [r for r in transit if low <= r["truth"]["depth"] < high], recovered
                ),
            }
            for low, high in levels
        ],
        "lens_recovery": rate(lenses, recovered),
        "supported_lens_recovery": rate(
            lenses,
            lambda r: recovered(r)
            and r["match"].get("vetting_status") in ("candidate", "partial"),
        ),
        "lens_recovery_by_centered_snr": by_strength(lenses),
        "lens_characterization": {
            "classified_timescale": rate(
                supported_lenses, lambda r: "timescale_class_match" in r["match"]
            ),
            "correct_timescale_class": rate(
                supported_lenses,
                lambda r: r["match"].get("timescale_class_match") is True,
            ),
            "correct_among_classified": rate(
                [r for r in supported_lenses if "timescale_class_match" in r["match"]],
                lambda r: r["match"]["timescale_class_match"],
            ),
            "unresolved_variability": rate(
                matched_lenses,
                lambda r: r["match"].get("vetting_status") == "unresolved_variability",
            ),
            "einstein_time_within_20_percent": rate(
                matched_lenses,
                lambda r: abs(r["match"].get("t_e_relative_error", math.inf)) <= 0.2,
            ),
        },
        "covered_lens_recovery": rate(
            [r for r in lenses if r["coverage"]["covered"]], recovered
        ),
        "anomaly_recovery": rate(binary, anomaly),
        "covered_anomaly_recovery": rate(
            [
                r
                for r in binary
                if r["coverage"]["anomaly_covered"] and r["coverage"]["covered"]
            ],
            anomaly,
        ),
        "single_lens_anomaly_alerts": rate(
            [r for r in lenses if "anomaly" not in r["truth"]],
            lambda r: any(s.get("anomalies") for s in r["signals"]),
        ),
        "control_alerts": rate(controls, flagged),
        "control_alerts_by_kind": {
            kind: rate(controls, lambda r: any(s["kind"] == kind for s in r["signals"]))
            for kind in ("transit", "single_dip", "microlensing", "short_lens")
        },
        "impostor_alerts": rate(impostors, flagged),
        "impostor_alerts_without_flags": rate(
            impostors, lambda r: any(not s.get("flags") for s in r["signals"])
        ),
        "signals_to_review": returned,
        "curves_to_review": rate(ok, flagged),
        "signals_per_1000_test_curves": 1000 * returned / len(ok) if ok else None,
        "search_seconds": search_s,
        "search_curves_per_second": len(ok) / search_s if search_s else None,
        "by_scenario": by_scenario,
    }
