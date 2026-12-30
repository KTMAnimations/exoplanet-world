"""Human-readable evidence, built from the same records as the exported tables."""

from __future__ import annotations

import html
import re
from datetime import date, timedelta

import numpy as np


_NAMES = {
    "transit": "Periodic dimming",
    "single_dip": "Single dimming event",
    "microlensing": "Microlensing fit",
    "short_lens": "Short microlensing fit",
}
_LIMITS = {
    "synthetic": "Synthetic or injected data. Use only for testing. No astronomical discovery can be inferred.",
    "commissioning": "Commissioning or calibration data. Verify product quality, pointing and timing independently before scientific use.",
    "imported": "Imported observations. Their origin, calibration and time scale require independent verification.",
    "science": "Science observations. This automated analysis does not establish a planet or a discovery.",
    "unknown": "Observation origin unknown. Establish provenance and calibration before scientific use.",
}
_FOLLOW_UP = {
    "transit": "Test the frozen period and epoch on new data. Check half and double periods, odd and even depths, a secondary eclipse and a moving photocenter.",
    "single_dip": "Recover the event in independent photometry and seek additional dips. One dip cannot define a unique period or future transit window.",
    "microlensing": "Obtain independent measurements spanning both wings and the baseline. Compare single and binary lenses, binary sources and stellar variability.",
    "short_lens": "Request high-cadence coverage if the event is ongoing. Verify the baseline, finite-source effects, moving objects, flares and unresolved hosts.",
}


def _signal_title(signal):
    if not signal:
        return "Search without a reported signal"
    if (signal.get("vetting") or {}).get("status") == "unresolved_variability":
        return "Unresolved brightness variation"
    return _NAMES[signal["kind"]]


def _text(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, float):
        return f"{value:.7g}"
    plain = " ".join(str(value).split())
    return re.sub(r"([\\|`*[\]{}!#])", r"\\\1", html.escape(plain, quote=False))


def _time(value):
    return f"{value:.8f}" if value is not None else "—"


def _ppm(value):
    return f"{value * 1e6:.4g}" if value is not None else "—"


def _table(headers, rows):
    if not rows:
        return ""
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    for row in rows[:24]:
        lines.append("| " + " | ".join(map(_text, row)) + " |")
    if len(rows) > 24:
        lines.append(
            f"\nShowing 24 of {len(rows)} rows. See the complete machine-readable record."
        )
    return "\n".join(lines)


def _key_values(mapping, keys):
    return _table(
        ("Quantity", "Estimate"), [(label, mapping.get(k)) for k, label in keys]
    )


def _bullets(flags):
    if isinstance(flags, str):
        flags = [flags]
    return "\n".join(f"- {_text(flag)}" for flag in flags or [])


def _diagnostics(diagnostics):
    rows = []

    def walk(prefix, obj):
        for key, value in obj.items():
            name = f"{prefix} / {key}" if prefix else key
            if isinstance(value, dict):
                walk(name, value)
            elif not isinstance(value, list) and value is not None:
                if key in ("epoch", "start", "end", "baseline_end") and isinstance(
                    value, (float, int)
                ):
                    value = _time(value)
                rows.append((name, value))

    if isinstance(diagnostics, dict):
        walk("", diagnostics)
    rows.sort(key=lambda item: not item[0].endswith(("reason", "status", "error")))
    return _table(("Diagnostic", "Value"), rows)


def _coverage(meta, curve):
    valid = curve.valid
    bands, counts = np.unique(curve.band, return_counts=True)
    rows = []
    for name in bands[np.argsort(-counts, kind="stable")][:24]:
        band = curve.band == name
        accepted = band & valid
        t = curve.time[accepted]
        rows.append(
            (
                name,
                int(band.sum()),
                len(t),
                _time(t[0]) if len(t) else None,
                _time(t[-1]) if len(t) else None,
                np.max(np.diff(t)) if len(t) > 1 else None,
            )
        )
    return [
        "## Observations",
        f"{valid.sum():,} of {len(valid):,} exposures pass the input filters. "
        f"Nonzero quality flags exclude {np.sum(curve.quality != 0):,} rows. "
        f"Flux, error and exposure checks exclude {np.sum(~valid & (curve.quality == 0)):,} additional rows. "
        "A search can apply further cuts. See diagnostics and the rows used for plotting.",
        f"Time is in **{_text(curve.time_system)}** days. Input flux is {_text(curve.flux_kind)} "
        f"in {_text(meta['metadata'].get('flux_unit') or 'native units')}.",
        _table(("Band", "Rows", "Usable", "First", "Last", "Max gap (d)"), rows),
        "Only the 24 most sampled bands are shown." if len(bands) > 24 else "",
        "Check the observer position and barycentric correction before combining epochs or planning follow-up."
        if curve.time_system != "BJD_TDB"
        else "",
    ]


def _transit(s):
    fit = s.get("fits") or {}
    physical = fit.get("physical") or {}
    trapezoid = fit.get("trapezoid") or {}
    vet = s.get("vetting") or {}
    predictions = s.get("predictions") if s.get("period_days") else None
    return [
        "## Dimming model",
        _table(
            ("Quantity", "Estimate", "Reported uncertainty"),
            [
                ("Center (d)", _time(s.get("epoch")), s.get("epoch_err_days")),
                ("Period (d)", s.get("period_days"), s.get("period_err_days")),
                (
                    "Duration (h)",
                    s.get("duration_hours"),
                    trapezoid.get("duration_err_hours"),
                ),
                ("Depth (ppm)", _ppm(s.get("depth")), _ppm(s.get("depth_err"))),
                (
                    "Radius ratio",
                    physical.get("radius_ratio"),
                    physical.get("radius_ratio_err"),
                ),
            ],
        ),
        f"Trapezoid fit **{_text(trapezoid.get('status', 'unavailable'))}**. "
        f"Physical fit **{_text(physical.get('status', 'unavailable'))}**. "
        "Radius estimates depend on the assumed host, orbital geometry and dilution.",
        _text(physical["reason"]) if physical.get("reason") else "",
        _key_values(
            physical,
            [
                ("impact_parameter", "Impact parameter"),
                ("scaled_axis", "a / R★"),
                ("inclination_deg", "Inclination (deg)"),
                ("grazing", "Grazing geometry"),
                ("companion_radius_earth", "Conditional radius (Earth radii)"),
            ],
        )
        if physical.get("status") == "fitted"
        else "",
        "### Individual events",
        _table(
            ("Cycle", "Center (d)", "Points", "Depth (ppm)", "Error (ppm)", "S/N"),
            [
                (
                    e.get("cycle"),
                    _time(e.get("epoch")),
                    e.get("points"),
                    _ppm(e.get("depth")),
                    _ppm(e.get("depth_err")),
                    e.get("snr"),
                )
                for e in s.get("events") or []
            ],
        )
        or "No event-level measurements available.",
        "### False-positive checks",
        _key_values(
            vet,
            [
                ("odd_even_sigma", "Odd–even difference (σ)"),
                ("secondary_snr", "Secondary S/N"),
                ("secondary_phase", "Secondary phase"),
                ("snr_without_strongest", "S/N without strongest event"),
                ("red_noise_factor", "Correlated-noise factor"),
                ("depth_scatter_chi2", "Depth scatter χ²"),
                ("positive_snr", "Positive excursion S/N"),
            ],
        ),
        _table(
            ("Band", "Depth (ppm)", "Error (ppm)", "S/N", "Status"),
            [
                (
                    b.get("band"),
                    _ppm(b.get("depth")),
                    _ppm(b.get("depth_err")),
                    b.get("snr"),
                    b.get("status"),
                )
                for b in vet.get("bands") or []
            ],
        ),
        _table(
            ("Alternative period (d)", "Epoch (d)", "Events", "Supported", "S/N"),
            [
                (
                    a.get("period_days"),
                    _time(a.get("epoch")),
                    a.get("event_count"),
                    a.get("supported_events"),
                    a.get("snr"),
                )
                for a in s.get("aliases") or []
            ],
        ),
        "### Predicted windows",
        _table(
            (
                "Cycle",
                "Start (d)",
                "Center (d)",
                "Center error (d)",
                "End (d)",
                "Resolved",
            ),
            [
                (
                    p.get("cycle"),
                    _time(p.get("start")),
                    _time(p.get("epoch")),
                    p.get("epoch_err_days"),
                    _time(p.get("end")),
                    p.get("timing_resolved"),
                )
                for p in predictions or []
            ],
        )
        or "No future windows supplied.",
        "Windows use the stated time system and period hypothesis. Unresolved windows are unreliable. Check cycle count, alternative periods, "
        "observer light-travel time and prediction errors before scheduling."
        if predictions
        else "",
    ]


def _unconstrained(signal):
    vet = signal.get("vetting") or {}
    return (
        vet.get("status") == "unresolved_variability"
        or vet.get("weak_geometry")
        or vet.get("timescale_status") == "unconstrained"
    )


def _binary_checks(binary):
    """Keep numerical solutions visible even when they fail a review check."""
    if not binary.get("best"):
        return []
    check = binary.get("mass_ratio_check") or {}
    peak = check.get("largest_residual") or {}
    strongest = check.get("strongest_point") or {}
    trials = check.get("trials") or {}
    heading = (
        "Local solution only. These checks cannot rule out other mass ratios."
        if check.get("status") == "local_fit"
        else "Treat the mass ratio as a trial value. Some checks failed or are incomplete."
        if check
        else "Only a local solution is available. Refit to check the mass ratio."
    )
    return [
        f"**{heading}**",
        _bullets(check.get("reasons")),
        _table(
            (
                "Geometry",
                "Mass ratio q",
                "Separation s",
                "Δχ² from best",
                "Converged",
                "At bound",
            ),
            [
                (
                    solution.get("configuration"),
                    solution.get("q"),
                    solution.get("s"),
                    solution.get("delta_chi2_from_best", 0),
                    solution.get("converged"),
                    solution.get("at_bound"),
                )
                for solution in [binary["best"], *(binary.get("alternatives") or [])]
            ],
        ),
        _table(
            ("Trial q", "Status", "Δχ² at fixed geometry"),
            [
                (
                    v.get("q"),
                    str(v.get("status", "")).replace("_", " "),
                    v.get("delta_chi2"),
                )
                for v in trials.values()
            ],
        ),
        "Only the source and baseline fluxes were refitted at altered q. "
        "An alternative within one χ² unit or better shows ambiguity. This is not a confidence interval."
        if trials
        else "",
        _table(
            ("Band", "Start", "End", "Points", "Largest signed residual sum / √N"),
            [
                (
                    peak.get("band"),
                    _time(peak.get("start")),
                    _time(peak.get("end")),
                    peak.get("points"),
                    peak.get("score"),
                )
            ]
            if peak
            else [],
        ),
        _table(
            ("Band", "Influential epoch", "Point Δχ²", "Remaining ΔBIC vs single lens"),
            [
                (
                    strongest.get("band"),
                    _time(strongest.get("epoch")),
                    strongest.get("delta_chi2"),
                    strongest.get("remaining_delta_bic"),
                )
            ]
            if strongest
            else [],
        ),
        "The last comparison excludes the point most favorable to the binary, keeping parameters and the original penalty fixed."
        if strongest
        else "",
    ]


def _lensing(s):
    binary = s.get("binary_lens") or {}
    best = binary.get("best") or {}
    alternatives = s.get("alternatives") or {}
    parallax = alternatives.get("parallax") or {}
    single = s.get("single_lens") or {}
    color = s.get("achromaticity") or {}
    vet = s.get("vetting") or {}
    geometry = vet.get("geometry_test") or {}
    uncertain = _unconstrained(s)
    return [
        "## Lensing model",
        "**Einstein time unconstrained.** The timescale, impact parameter and flux decomposition "
        "below describe one trial solution. Local errors cannot capture competing geometries."
        if uncertain
        else "The local Einstein time uncertainty overlaps the short-event threshold."
        if vet.get("timescale_status") == "threshold_overlap"
        else "",
        _key_values(
            {**s, "epoch": _time(s.get("epoch"))},
            [
                ("epoch", "Peak epoch (d)"),
                ("epoch_err_days", "Peak error (d)"),
                ("duration_hours", "FWHM (h)"),
                (
                    "t_e_days",
                    "Trial Einstein time (d)" if uncertain else "Einstein time (d)",
                ),
                ("t_e_err_days", "Local Einstein time error (d)"),
                ("u0", "Impact parameter"),
                ("rho", "Normalized source radius"),
                ("stage", "Coverage"),
                ("delta_chi2", "Δχ² for event"),
                ("leave_one_out_delta_chi2", "Leave-one-out Δχ²"),
                ("event_noise_scale", "Event noise scale"),
            ],
        ),
        _key_values(
            geometry,
            [
                ("local_baseline_points", "Baseline points in the peak window"),
                ("separated_baseline_points", "Baseline points across gaps"),
                ("gap_count", "Large gaps"),
                (
                    "factor_three_delta_chi2",
                    "Best Δχ² at one-third or three times the trial Einstein time",
                ),
            ],
        )
        if geometry
        else "",
        _table(
            ("Trial", "Einstein time (d)", "Within bounds", "Δχ²"),
            [
                (
                    label,
                    trial.get("t_e_days"),
                    trial.get("admissible"),
                    trial.get("delta_chi2"),
                )
                for label, trial in (geometry.get("factor_three_trials") or {}).items()
            ],
        ),
        "These trials keep peak epoch and effective width parameters fixed and refit the fluxes. "
        "A Δχ² of one or less demonstrates ambiguity. A larger value cannot exclude other solutions."
        if geometry
        else "",
        f"Single-lens model **{_text(single.get('model'))}**. "
        f"Achromaticity **{_text(color.get('status', 'unavailable'))}**.",
        _table(
            ("Band", "Baseline flux", "Source flux", "Blend flux", "χ²"),
            [
                (
                    band,
                    fit.get("baseline_flux"),
                    fit.get("source_flux"),
                    fit.get("blend_flux"),
                    fit.get("chi2"),
                )
                for band, fit in (single.get("bands") or {}).items()
            ],
        ),
        "### Residual features",
        _table(
            ("Center (d)", "Band", "Sign", "Duration (h)", "Points", "S/N"),
            [
                (
                    _time(a.get("epoch")),
                    a.get("band"),
                    a.get("sign"),
                    a.get("duration_hours"),
                    a.get("n_points"),
                    a.get("snr"),
                )
                for a in s.get("anomalies") or []
            ],
        )
        or "No residual features reported.",
        f"Binary-lens fit **{_text(binary.get('status', 'unavailable'))}**.",
        _text(binary["reason"]) if binary.get("reason") else "",
        *_binary_checks(binary),
        _key_values(
            best,
            [
                ("q", "Mass ratio q"),
                ("s", "Projected separation s (Einstein radii)"),
                ("alpha_rad", "Trajectory angle (rad)"),
                ("rho", "Normalized source radius"),
                ("chi2", "χ²"),
                ("reduced_chi2", "Reduced χ²"),
                ("delta_chi2", "Δχ² for binary model"),
                ("delta_bic", "ΔBIC vs single lens"),
                ("delta_bic_vs_parallax", "ΔBIC vs single lens with parallax"),
                ("delta_bic_vs_two_source", "ΔBIC vs two sources"),
            ],
        )
        if best
        else "",
        _table(
            ("Alternative", "Status", "χ²", "BIC"),
            [
                (name, fit.get("status"), fit.get("chi2"), fit.get("bic"))
                for name, fit in alternatives.items()
                if isinstance(fit, dict)
            ],
        )
        if isinstance(alternatives, dict)
        else "",
        _key_values(
            parallax,
            [
                ("pi_e_north", "North parallax component"),
                ("pi_e_north_err", "North component error"),
                ("pi_e_east", "East parallax component"),
                ("pi_e_east_err", "East component error"),
                ("pi_e", "Microlens parallax amplitude"),
                ("sign_delta_chi2", "Δχ² for opposite sign"),
                ("delta_bic", "BIC improvement with parallax"),
            ],
        )
        if parallax.get("status") == "fitted"
        else "",
        "Parallax depends on the supplied observer trajectory and can have competing sign solutions."
        if parallax.get("status") == "fitted"
        else "",
        "The epoch and its local uncertainty are conditional on the single-lens fit. "
        "Timescale alone does not measure mass. A fitted binary solution can be degenerate with other "
        "geometries or source variability. Inspect competing fits, sampling and noise before interpreting Δχ².",
    ]


def _eclipses(ctx):
    if not ctx.get("eclipse_limits"):
        return []
    lines = [
        "## Eclipse sensitivity",
        "The half-phase test fits a secondary at phase 0.5 of the trial period. "
        "The double-period test compares even and odd primary depths. "
        "Both use fixed centers and the original transit shape. Equal eclipses, "
        "other phases and other shapes can still mimic a transit.",
        "The conditional 95% upper limits cover the secondary depth or absolute "
        "depth difference. The 90% power column gives the size needed for 90% "
        "detection probability at the specified local threshold under the assumed "
        "Gaussian errors. Neither column is a planet probability.",
    ]
    for key, heading in (
        ("eclipse_limits", "Discovery data"),
        ("later_eclipse_limits", "Later observations"),
    ):
        data = ctx.get(key)
        if not data:
            continue
        rows, notes = [], []
        for name, label in (("secondary", "Half phase"), ("odd_even", "Even − odd")):
            test = data[name]
            rows.append(
                [
                    label,
                    test["event_count"],
                    _ppm(test["depth"]),
                    _ppm(test["depth_err"]),
                    test["upper_95_ppm"],
                    test["threshold_sigma"],
                    test["sensitivity_90_ppm"],
                ]
            )
            if test.get("reason"):
                notes.append(f"{label}. {test['reason']}")
            ratio = test.get("sensitivity_90_fraction_primary")
            if ratio is not None:
                notes.append(
                    f"{label}. A signal of {100 * ratio:.1f}% of the fitted primary depth "
                    "would be needed for 90% power under the assumed noise."
                )
            notes.extend(f"{label}. {flag}" for flag in test["flags"])
        lines.extend(
            [
                f"### {heading}",
                _table(
                    (
                        "Test",
                        "Events",
                        "Depth (ppm)",
                        "Error (ppm)",
                        "95% upper (ppm)",
                        "Threshold (σ)",
                        "90% power (ppm)",
                    ),
                    rows,
                ),
                _bullets([*data.get("flags", []), *notes]),
            ]
        )
    return lines


def _variation(loc):
    change = loc.get("variation") or {}
    if not change:
        return []
    diagnostics = change.get("diagnostics") or {}
    peak = diagnostics.get("without_peak_pixel") or {}
    trials = diagnostics.get("leave_one_pair_out") or {}
    return [
        "**Partial brightness change**. " + _text(change.get("status")) + ". "
        "The fitted profile selected brighter and fainter epochs. This locates variation only. "
        "No independent detection, unmagnified baseline or lens identification follows.",
        _table(
            ("Pairs", "Flagged cores", "Offset (px)", "Error (px)", "Difference S/N"),
            [
                [
                    change.get(k)
                    for k in (
                        "pair_count",
                        "flagged_cores",
                        "offset_px",
                        "offset_error_px",
                        "snr",
                    )
                ]
            ],
        ),
        _key_values(
            {
                "peak": diagnostics.get("unmasked_peak_pairs"),
                "offset": peak.get("offset_px"),
                "status": peak.get("status"),
                "kept": trials.get("same_status"),
                "count": trials.get("tested"),
                "shift": trials.get("max_shift_px"),
            },
            [
                ("peak", "Pairs with usable peak pixel"),
                ("offset", "Offset without peak pixel (px)"),
                ("status", "Position without peak pixel"),
                ("kept", "Pair omissions retaining the classification"),
                ("count", "Pair omissions tested"),
                ("shift", "Largest shift after omitting a pair (px)"),
            ],
        )
        if peak or trials
        else "",
        _text(change["reason"]) if change.get("reason") else "",
        _bullets(change.get("warnings")),
    ]


def _checks(context):
    loc = context.get("localization") or {}
    catalogs = context.get("catalogs") or {}
    host = catalogs.get("host") or {}
    return [
        "## Localization and catalog checks",
        f"Pixel localization **{_text(loc.get('status', 'unavailable'))}**. "
        f"Offset {_text(loc.get('offset_px'))} px, uncertainty {_text(loc.get('offset_error_px'))} px. "
        f"In-event frames {_text(loc.get('in_count'))}, comparison frames {_text(loc.get('out_count'))}.",
        _text(loc["reason"]) if loc.get("reason") else "",
        _bullets(loc.get("warnings")),
        *_variation(loc),
        f"Catalog result **{_text(catalogs.get('status', 'unchecked'))}**. "
        f"Coverage {_text(catalogs.get('coverage', 'unknown'))}. Host {_text(host.get('status', 'unresolved'))}. "
        "Coverage refers only to the configured queries. A missing match cannot establish novelty.",
        _bullets(catalogs.get("flags")),
        _table(
            ("Catalog", "Status", "Rows", "Retrieved"),
            [
                (
                    row.get("catalog"),
                    row.get("status"),
                    row.get("rows"),
                    row.get("retrieved_at"),
                )
                for row in catalogs.get("checks") or []
            ],
        ),
        _table(
            ("Catalog", "Object", "Classification", "Separation (arcsec)", "Relation"),
            [
                (
                    row.get("catalog"),
                    row.get("name"),
                    row.get("classification"),
                    row.get("separation_arcsec"),
                    row.get("relation"),
                )
                for row in catalogs.get("matches") or []
            ],
        ),
    ]


def _calibration(cal):
    if not cal:
        return []
    ci = cal.get("ci95")
    return [
        "## Conditional null test",
        f"Status **{_text(cal.get('status'))}**. {_text(cal.get('reason')) if cal.get('reason') else ''}".strip(),
        _key_values(
            cal,
            [
                ("statistic", "Statistic"),
                ("observed_score", "Observed score"),
                ("min_period_days", "Minimum tested period (d)"),
                ("max_period_days", "Maximum tested period (d)"),
                ("trials", "Trials"),
                ("shuffled_points", "Shuffled samples"),
                ("exceedances", "Exceedances"),
                ("p_value", "Conditional p-value"),
                ("resolution", "Monte Carlo resolution"),
                ("block_days", "Block length (d)"),
                ("seed", "Seed"),
            ],
        )
        if cal.get("status") == "measured"
        else "",
        f"The 95% interval for the simulated exceedance rate spans {_text(ci[0])} to {_text(ci[1])}."
        if ci and len(ci) == 2
        else "",
        "This tests the chosen statistic against the specified resampling procedure. "
        "The finite trial count limits resolution. Planet probability and a survey-wide false alarm rate remain unknown.",
        _bullets(cal.get("flags")),
        _bullets(cal.get("limitations")),
    ]


def _position(src):
    if src["ra_deg"] is None:
        return "No sky position was supplied."
    return f"ICRS position (deg) {_time(src['ra_deg'])}, {_time(src['dec_deg'])}."


def _records(rows):
    return [r for r in rows or [] if isinstance(r, dict)]


def _period_relation(value):
    return {
        "half_period": "half the published period",
        "same_period": "the published period",
        "double_period": "twice the published period",
    }.get(value, "a published period or harmonic")


def _prior_clue(history, records):
    nearest = min(
        records,
        key=lambda row: row["separation_arcsec"]
        if isinstance(row.get("separation_arcsec"), (int, float))
        else np.inf,
    )
    name = _text(nearest.get("name") or "a catalog object")
    separation = nearest.get("separation_arcsec")
    hours = history.get("period_hours")
    delta = nearest.get("delta_seconds")
    subject = (
        f"The {_text(hours)} h VIRAC2 Ks peak" if hours else "The historical Ks peak"
    )
    relation = _period_relation(nearest.get("relation"))
    message = f"**Prior variability requires review.** {subject} is consistent with {relation} of {name}."
    if isinstance(separation, (int, float)):
        kind = (
            "eclipsing binary"
            if nearest.get("classification") == "eclipsing_binary"
            else "object"
        )
        message += f" The cataloged {kind} is {separation:.4g} arcsec from the target."
    if isinstance(delta, (int, float)):
        message += f" The periods differ by {abs(delta):.4g} s after accounting for the period ratio."
    return (
        message
        + " Resolve the variable source on the images before attributing the event to the target."
    )


def _assessment(context):
    """Surface an earlier identification even when no automatic assessment ran."""
    advice = context.get("assessment") or {}
    catalog = context.get("catalogs") or {}
    history = context.get("historical") or {}
    known = _records(history.get("known_period_matches"))
    parts = []
    if known:
        parts.append(_prior_clue(history, known))
    elif catalog.get("status") in ("matched", "possible_match"):
        matches = _records(catalog.get("matches"))
        obj = matches[0].get("name") if matches else None
        parts.append(
            "**Possible prior identification.** Check "
            + (_text(obj) if obj else "the reported counterpart")
            + " against the target position, timing and independent photometry before claiming novelty."
        )
    elif history.get("status") == "periodic_lead":
        parts.append(
            "**Historical variability requires review.** Confirm which source varies and check for aliases."
        )
    if not advice and (context.get("field_vetting") or {}).get("status") == "review":
        parts.append(
            "**Field coincidences require review.** Check other sources and shared exposures before interpretation."
        )
    if advice:
        disposition = str(advice.get("disposition") or "unavailable").replace("_", " ")
        checks = advice.get("applied_checks") or []
        parts.extend(
            [
                f"## Automated assessment · {_text(disposition)}",
                _bullets(advice.get("reasons")),
                "### Recommended checks" if advice.get("next_steps") else "",
                _bullets(advice.get("next_steps")),
                "Checks applied include " + ", ".join(_text(k) for k in checks) + "."
                if checks
                else "",
            ]
        )
    return parts


def _mjd_day(value):
    if not isinstance(value, (int, float)) or not 50000 < value < 70000:
        return "—"
    # A calendar label for the integer part of the *published* MJD.
    return (date(1858, 11, 17) + timedelta(days=int(value))).isoformat()


_OGLE_CREDIT = (
    "Optical photometry from the OGLE Collection of Variable Stars. "
    "[Soszyński et al. (2016), Acta Astron. 66, 405](https://acta.astrouw.edu.pl/Vol66/n4/a_66_4_1.html)."
)
_OGLE_CLOCKS = {
    "catalog": "Saved VizieR ephemeris",
    "linear": "Linear drift",
    "quadratic": "Quadratic drift",
    "recent_linear": "Recent linear drift",
}


def _ogle_percent(value):
    return f"{100 * value:.3g}%" if isinstance(value, (int, float)) else None


def _ogle(record, *, brief=False):
    if not record:
        return []
    name = _text(record.get("name") or "the cataloged source")
    parts = [
        "## OGLE-IV blend check",
        f"Comparison with {name} in the OGLE I band. "
        "A nearby star could contribute light to the Roman aperture. The source of the variation remains uncertain.",
        "Timing offsets use the period and primary eclipse epoch from the saved VizieR match "
        "(`J/AcA/66/405/ecl`). Other releases may have a different ephemeris.",
    ]
    if record.get("status") != "compared":
        parts.append(
            "**Insufficient data.** "
            + _text(record.get("reason") or "The comparison could not be evaluated.")
        )
    else:
        method = record.get("selected_model")
        models = _records(record.get("models"))
        selected = next((r for r in models if r.get("method") == method), {})
        template = selected.get("omitted_visit_rms_fraction")
        controls = [
            (label, record.get(key + "_omitted_rms_fraction"))
            for key, label in (
                ("constant", "Constant flux"),
                ("linear", "Linear trend"),
                ("quadratic", "Quadratic trend"),
            )
        ]
        scores = [
            (value, label)
            for label, value in controls
            if isinstance(value, (int, float))
        ]
        parts.append(
            f"The optical timing model was **{_text(_OGLE_CLOCKS.get(method, method))}**. "
            "Only OGLE seasons informed the timing choice. A flux offset and nonnegative scale were "
            f"then fitted to the Roman {_text(record.get('band') or 'target')} data. "
            "Correlation measures shape agreement and cannot establish an identification or detection significance."
        )
        if scores and isinstance(template, (int, float)):
            best, label = min(scores)
            parts.append(
                f"With one Roman visit omitted at a time, the template RMS error was {_ogle_percent(template)} "
                f"of the median flux. The lowest error among the simple time trends was {_ogle_percent(best)} "
                f"for the {label.lower()} model. Lower errors indicate closer predictions for these visits."
            )
        elif template is None:
            parts.append(
                "No held-out Roman visit score is available for the selected template. Its fitted residuals describe "
                "the same Roman measurements used to adjust the flux scale and offset."
            )
        if not brief:
            parts.extend(
                [
                    _table(
                        (
                            "VizieR period (d)",
                            "Primary epoch (HJD)",
                            "Separation (arcsec)",
                            "Optical rows",
                            "Optical rows used",
                        ),
                        [
                            (
                                _time(record.get("period_days")),
                                _time(record.get("epoch_hjd")),
                                record.get("separation_arcsec"),
                                record.get("rows"),
                                record.get("used"),
                            )
                        ],
                    ),
                    _table(
                        (
                            "Roman filter",
                            "Available samples",
                            "Samples used",
                            "Visits",
                            "Timing anchor (HJD)",
                        ),
                        [
                            (
                                record.get("band"),
                                record.get("available_observations"),
                                record.get("observations"),
                                record.get("visits"),
                                _time(record.get("anchor_hjd")),
                            )
                        ],
                    ),
                    "Roman sample dates use BJD_TDB. The optical comparison uses an approximate conversion to "
                    "heliocentric dates. Lines join predictions evaluated at the Roman exposures. Residuals "
                    "show observed flux minus the selected template as a percentage of the Roman median.",
                    "### Optical timing forecasts",
                    _table(
                        (
                            "Timing model",
                            "Shift (cycles)",
                            "Offset (min)",
                            "Median forecast error (min)",
                            "Pearson r",
                            "Fit RMS",
                            "Omitted-visit RMS",
                        ),
                        [
                            (
                                _OGLE_CLOCKS.get(r.get("method"), r.get("method")),
                                r.get("phase_shift"),
                                r.get("offset_minutes"),
                                r.get("median_backtest_error_minutes"),
                                r.get("pearson"),
                                _ogle_percent(r.get("template_rms_fraction")),
                                _ogle_percent(r.get("omitted_visit_rms_fraction")),
                            )
                            for r in models
                        ],
                    ),
                    "Timing errors compare predictions against later OGLE seasons. Flux errors are percentages of "
                    "the Roman median. Omitted-visit predictions use only the other visits to fit the flux scale and offset.",
                    _table(
                        ("Roman time trend", "Omitted-visit RMS"),
                        [(label, _ogle_percent(value)) for label, value in controls],
                    )
                    if scores
                    else "",
                    "### OGLE seasonal offsets" if record.get("seasons") else "",
                    _table(
                        (
                            "Season",
                            "Median HJD",
                            "Points",
                            "Primary phase",
                            "Offset (min)",
                        ),
                        [
                            (
                                r.get("year"),
                                _time(r.get("median_hjd")),
                                r.get("n"),
                                r.get("primary_phase"),
                                r.get("offset_minutes"),
                            )
                            for r in _records(record.get("seasons"))
                        ],
                    ),
                    "### Absolute timing errors in held-out OGLE seasons (minutes)"
                    if record.get("backtests")
                    else "",
                    _table(
                        ("Test year", "Trained through", *_OGLE_CLOCKS.values()),
                        [
                            (
                                r.get("year"),
                                r.get("last_training_year"),
                                *(
                                    (r.get("absolute_error_minutes") or {}).get(k)
                                    for k in _OGLE_CLOCKS
                                ),
                            )
                            for r in _records(record.get("backtests"))
                        ],
                    ),
                ]
            )
    if not brief:
        parts.extend(
            [
                _bullets(record.get("limitations")),
                f"Comparison recorded {_text(record['checked_at'])}. See the OGLE entry in metadata.json for data provenance."
                if record.get("checked_at")
                else "",
            ]
        )
    return [*parts, _OGLE_CREDIT]


def _historical(history):
    if not history:
        return []
    if not history.get("source_id"):
        return [
            "## Historical infrared variability",
            f"VIRAC2 status **{_text(history.get('status', 'unavailable'))}**. No unique source was selected.",
            _text(history["reason"]) if history.get("reason") else "",
            _bullets(history.get("flags")),
        ]
    start, end = history.get("start_mjd"), history.get("end_mjd")
    snapshot = history.get("snapshot") or {}
    rejected = history.get("excluded") or {}
    method = history.get("method") or {}
    periods = _records(history.get("known_period_matches"))
    rows = (
        [
            (
                "Historical peak",
                history.get("period_days"),
                history.get("period_hours"),
                history.get("semiamplitude_mag"),
                history.get("grouped_fap"),
            )
        ]
        if history.get("period_days")
        else []
    )
    return [
        "## Historical infrared variability",
        f"VIRAC2 {_text(history.get('source_id'))}. "
        "The counterpart and period remain provisional. The comparison uses only published VIRAC2 dates. "
        "No phase or epoch is transferred between surveys.",
        _table(
            (
                "Association",
                "Status",
                "Separation (arcsec)",
                "Observations",
                "Groups",
                "Span (days)",
            ),
            [
                tuple(
                    history.get(k)
                    for k in (
                        "association",
                        "status",
                        "separation_arcsec",
                        "samples",
                        "groups",
                        "span_days",
                    )
                )
            ],
        ),
        f"Accepted Ks epochs span {_mjd_day(start)} to {_mjd_day(end)} "
        f"(MJD {_time(start)} to {_time(end)} as published). Calendar labels use integer MJD."
        if start is not None and end is not None
        else "",
        f"Historical query checked {_text(history.get('checked_at'))}. "
        f"Epoch data retrieved {_text(snapshot.get('retrieved_at'))}. "
        f"Counterpart catalog checked {_text(history.get('catalog_checked_at'))}."
        if history.get("checked_at") or snapshot.get("retrieved_at")
        else "",
        _table(
            ("Other filters", "Missing or invalid", "Flagged", "Duplicate"),
            [
                [
                    rejected.get(key)
                    for key in ("other_filter", "missing", "flagged", "duplicate")
                ]
            ],
        )
        if rejected
        else "",
        _table(
            (
                "Statistic",
                "Period (d)",
                "Period (h)",
                "Semiamplitude (mag)",
                "Grouped false-alarm estimate",
            ),
            rows,
        ),
        f"Period search used {_text(method.get('name'))} with {_text(method.get('time_groups'))} groups. "
        "The false-alarm estimate is conditional on the assumed noise and sampling. It cannot identify the variable star."
        if rows and method.get("name")
        else "",
        "### Published period comparisons" if periods else "",
        _table(
            (
                "Object",
                "Classification",
                "Separation (arcsec)",
                "Published period (d)",
                "Historical peak",
                "Difference (s)",
            ),
            [
                (
                    m.get("name"),
                    m.get("classification"),
                    m.get("separation_arcsec"),
                    m.get("catalog_period_days"),
                    _period_relation(m.get("relation")),
                    m.get("delta_seconds"),
                )
                for m in periods
            ],
        ),
        "The difference is the historical period minus the stated multiple of the published period."
        if periods
        else "",
        _table(
            ("Peak period (h)", "Frequency (1/d)", "Power", "Window power"),
            [
                (
                    r.get("period_hours"),
                    r.get("frequency_per_day"),
                    r.get("power"),
                    r.get("window_power"),
                )
                for r in _records(history.get("peaks"))
            ],
        ),
        _table(
            (
                "Alternative",
                "Period (h)",
                "Power",
                "Window power",
                "Offset window power",
            ),
            [
                (
                    r.get("kind"),
                    r.get("period_hours"),
                    r.get("power"),
                    r.get("window_power"),
                    r.get("offset_window_power"),
                )
                for r in _records(history.get("aliases"))
            ],
        ),
        _bullets(history.get("flags")),
    ]


def _paired_photometry(pair):
    if not pair:
        return []
    metrics = pair.get("metrics") or {}
    shape = metrics.get("lens_shape") or {}
    limit = shape.get("max_unblended_fractional_change")
    change = []
    if limit is not None:
        change = [
            f"At the frozen single-lens geometry the unblended change over the sampled times is at most {_ppm(limit)} ppm. "
            "A nonnegative constant blend can only reduce it. These fitted changes describe the sampled range, not a baseline-to-peak excursion.",
            _table(
                ("Reduction", "Fitted change (ppm)", "Error (ppm)", "S/N"),
                [
                    (
                        label,
                        _ppm(value.get("fractional_change")),
                        _ppm(value.get("error")),
                        value.get("snr"),
                    )
                    for key, label in (("catalog", "Catalog"), ("image", "Image"))
                    if (value := shape.get(key))
                ],
            ),
        ]
    return [
        "## Paired photometry",
        f"Catalog and image comparison **{_text(pair.get('status', 'unavailable'))}**. "
        "Both reductions reuse photons from the same calibrated WFI exposures. "
        "Agreement cannot independently confirm the signal.",
        _text(pair["reason"]) if pair.get("reason") else "",
        _table(
            ("Shared exposures", "Usable pairs", "In event", "Baseline"),
            [
                [
                    pair.get(k)
                    for k in (
                        "shared_count",
                        "paired_count",
                        "in_count",
                        "baseline_count",
                    )
                ]
            ],
        ),
        "No matched baseline was available." if pair.get("baseline_count") == 0 else "",
        _table(
            ("Reduction", "Signed excursion (ppm)", "S/N"),
            [
                (label, _ppm(pair.get(key + "_depth")), pair.get(key + "_snr"))
                for key, label in (("catalog", "Catalog"), ("image", "Image"))
            ],
        ),
        "Positive excursion is in the event direction. Negative excursion indicates the opposite direction.",
        *change,
        *_variation(pair.get("fixed_localization") or {}),
        _bullets(pair.get("flags")),
    ]


def _field_vetting(field):
    if not field:
        return []
    shared = field.get("shared_exposures") or {}
    timing = field.get("ephemerides") or {}
    windows = []
    for event in _records(shared.get("events")):
        for key, label in (("window", "Window"), ("target_peak", "Peak exposure")):
            test = event.get(key)
            if not test and key != "window":
                continue
            test = test or {}
            when = event.get("epoch") if key == "window" else test.get("time")
            windows.append(
                (
                    _time(when),
                    event.get("role"),
                    label,
                    event.get("sign"),
                    test.get("reference_stars", event.get("reference_stars")),
                    test.get("median_directional_residual"),
                    test.get("reference_mad_scale"),
                    test.get("agreement_fraction"),
                    test.get("nominal_adjusted_tail"),
                    test.get("review", event.get("status")),
                )
            )
    pairs = []
    for item in _records(timing.get("matches")):
        ratio = item.get("period_ratio")
        pairs.append(
            (
                item.get("source_id"),
                item.get("relation"),
                item.get("separation_arcsec"),
                item.get("nearby"),
                "/".join(map(str, ratio)) if ratio else None,
                item.get("shared_events"),
                item.get("shared_exposures"),
                item.get("maximum_epoch_difference_hours"),
            )
        )
    return [
        "## Field comparison",
        f"Status **{_text(field.get('status', 'unavailable'))}**."
        + (f" Band {_text(field['band'])}." if field.get("band") else "")
        + (
            f" Event dates use {_text(field['time_system'])} days."
            if field.get("time_system")
            else ""
        ),
        "Coincidences flag possible blends or shared calibration errors. A clean comparison cannot rule them out.",
        _bullets(field.get("flags")),
        "### Shared exposures" if shared else "",
        f"Status **{_text(shared.get('status', 'unavailable'))}**."
        + (
            f" Up to {_text(shared['reference_stars'])} comparison stars."
            if shared.get("reference_stars") is not None
            else ""
        )
        if shared
        else "",
        _text(shared["reason"]) if shared.get("reason") else "",
        _table(
            (
                "Date (d)",
                "Role",
                "Test",
                "Direction",
                "Stars",
                "Median residual",
                "MAD scale",
                "Agreement",
                "Adjusted tail",
                "Review",
            ),
            windows,
        ),
        "Residuals are scaled by local noise and signed toward the event. Agreement is the fraction of "
        "reference stars changing in that direction. Tail areas are screening diagnostics."
        if windows
        else "",
        "### Ephemerides" if timing else "",
        f"Status **{_text(timing.get('status', 'unavailable'))}**."
        + (
            f" Nearby matches {_text(timing['nearby_count'])}."
            if timing.get("nearby_count") is not None
            else ""
        )
        + (
            f" Independent distant matches {_text(timing['independent_distant_matches'])}."
            if timing.get("independent_distant_matches") is not None
            else ""
        )
        if timing
        else "",
        _text(timing["reason"]) if timing.get("reason") else "",
        _table(
            (
                "Source",
                "Relation",
                "Separation (arcsec)",
                "Nearby",
                "Period ratio",
                "Shared events",
                "Shared exposures",
                "Max offset (h)",
            ),
            pairs,
        ),
        _bullets(field.get("limitations")),
    ]


def _refinement(fit):
    if not fit:
        return []
    best = fit.get("signal") or {}
    return [
        "### Joint transit fit",
        f"Fit status **{_text(fit.get('status'))}**. Original and later observations are now combined. This fit cannot test its own predictions.",
        _table(
            (
                "Discovery points",
                "Later points",
                "Original period (d)",
                "Joint period (d)",
                "Period error (d)",
                "Joint epoch",
                "Epoch error (d)",
            ),
            [
                (
                    fit.get("discovery_points"),
                    fit.get("later_points"),
                    fit.get("original_period_days"),
                    _time(best.get("period_days")),
                    best.get("period_err_days"),
                    _time(best.get("epoch")),
                    best.get("epoch_err_days"),
                )
            ],
        ),
        _bullets(fit.get("flags")),
    ]


def _held_out(test):
    if not test:
        return ["No dedicated follow-up test recorded for this signal."]
    if test.get("model"):
        return [
            f"Frozen lens test **{_text(test.get('status'))}**. Model {_text(test.get('model'))}.",
            _text(test["reason"]) if test.get("reason") else "",
            _table(
                (
                    "New samples",
                    "Usable",
                    "χ²",
                    "χ² / point",
                    "Δχ² against baseline",
                    "Median residual (σ)",
                ),
                [
                    tuple(
                        test.get(k)
                        for k in (
                            "new_points",
                            "points",
                            "chi2",
                            "reduced_chi2",
                            "delta_chi2_vs_baseline",
                            "median_residual_sigma",
                        )
                    )
                ],
            ),
            _bullets(test.get("flags")),
        ]
    return [
        f"Held-out test **{_text(test.get('status'))}**.",
        _text(test["reason"]) if test.get("reason") else "",
        _table(
            (
                "New samples",
                "Events",
                "Depth (ppm)",
                "Error (ppm)",
                "S/N",
                "Depth change (σ)",
            ),
            [
                (
                    test.get("new_points"),
                    test.get("event_count"),
                    _ppm(test.get("depth")),
                    _ppm(test.get("depth_err")),
                    test.get("snr"),
                    test.get("contrast_sigma"),
                )
            ],
        )
        if test.get("status") == "measured"
        else "",
        _bullets(test.get("flags")),
    ]


def _refit_note(ctx):
    audit = (ctx.get("provenance") or {}).get("audit") or {}
    refit = ctx.get("field_refit") or audit.get("sensitivity")
    if not isinstance(refit, dict) or not refit:
        return ""
    parent = refit.get("baseline") or refit
    if not isinstance(parent, dict):
        return ""
    return (
        f"**Exposure sensitivity check.** Remeasured {_text(refit.get('retained_products', refit.get('retained')))} "
        f"exposures after excluding {_text(refit.get('excluded_products', refit.get('excluded')))} "
        f"from run {_text(parent.get('run_id'))}, revision {_text(parent.get('revision'))}. "
        "The measurements overlap the original search and cannot independently confirm it."
    )


def report(meta, curve):
    s, src, ctx = meta.get("signal"), meta["source"], meta["context"]
    kind = s["kind"] if s else None
    review = ctx.get("review") or {}
    follow = meta.get("follow_curve")
    prior = (ctx.get("diagnostics") or {}).get("frozen_predictions") or []
    label = _signal_title(s)
    if not s and ctx.get("status") == "failed":
        label = "Search failed"
    provenance = " ".join(
        f"{label} {_text(ctx[key])}."
        for key, label in (
            ("program", "Program"),
            ("run_id", "Run"),
            ("revision", "Revision"),
            ("version", "Pipeline"),
        )
        if ctx.get(key) is not None
    )
    parts = [
        f"# {label} · {_text(src['source_id'])}",
        "**" + _LIMITS[meta["data_kind"]] + "**",
        _refit_note(ctx),
        "Unvalidated signal. S/N is a detection statistic. Planet probability and novelty remain unknown."
        if s
        else "Inspect search diagnostics for insufficient coverage, processing failures and detection limits. "
        "The absence of a reported signal cannot exclude companions.",
        " ".join((_position(src), provenance)).strip(),
        "A dash indicates an unavailable value. Target event times and predictions use the observation time system.",
        *_assessment(ctx),
        *_coverage(meta, curve),
        meta.get("model_note", ""),
    ]
    if s:
        parts.extend(
            [
                f"Search band **{_text(s.get('band') or s.get('primary_band'))}**. "
                f"S/N **{_text(s.get('snr'))}**. Events {_text(s.get('event_count'))}.",
                _bullets(s.get("flags")),
                *(_transit(s) if kind in ("transit", "single_dip") else _lensing(s)),
                *_eclipses(ctx),
                *_calibration(ctx.get("calibration")),
            ]
        )
    if s or ctx.get("catalogs") or ctx.get("localization"):
        parts.extend(_checks(ctx))
    parts.extend(_paired_photometry(ctx.get("paired_photometry")))
    parts.extend(_historical(ctx.get("historical")))
    if meta.get("history_note"):
        parts.append(meta["history_note"])
    parts.extend(_ogle(ctx.get("ogle")))
    parts.extend(_field_vetting(ctx.get("field_vetting")))
    if s:
        parts.extend(
            [
                "## Follow-up",
                _FOLLOW_UP[kind],
                f"The separate follow-up curve has {follow['valid']:,} usable rows of {follow['total']:,}. "
                "Only later observations can test a frozen prediction. "
                + _LIMITS[follow["data_kind"]]
                if follow
                else "",
                *_held_out(ctx.get("follow_up")),
                *_refinement(ctx.get("refinement")),
            ]
        )
    parts.extend(
        [
            "## Frozen predictions from previous revisions" if prior else "",
            _table(
                ("Prior result", "Status", "New points", "Events", "S/N", "Reason"),
                [
                    (
                        r.get("prior_result_id"),
                        r.get("status"),
                        r.get("new_points"),
                        r.get("event_count"),
                        r.get("snr"),
                        r.get("reason"),
                    )
                    for r in prior
                ],
            ),
            _bullets([warning for r in prior for warning in r.get("flags") or []]),
            "## Search diagnostics",
            _diagnostics(ctx.get("diagnostics")) or "No search diagnostics supplied.",
            _bullets(ctx.get("warnings")),
            "## Human review",
            f"Decision **{_text(review.get('decision', 'unreviewed'))}**."
            + (
                f" Recorded {_text(review['updated_at'])}."
                if review.get("updated_at")
                else ""
            ),
            _text(review.get("note")) if review.get("note") else "",
            "This report is private review material. No alert, claim or submission has been sent.",
        ]
    )
    return "\n\n".join(p for p in parts if p) + "\n"


def draft(meta):
    """A human handoff, deliberately never a ready-to-submit discovery claim."""
    src, s = meta["source"], meta["signal"]
    ctx = meta["context"]
    assessment = "\n\n".join(
        p
        for p in (
            _refit_note(ctx),
            *_assessment(ctx),
            *_ogle(ctx.get("ogle"), brief=True),
        )
        if p
    )
    title = _signal_title(s)
    if (ctx.get("assessment") or {}).get("disposition") == "counterpart" or (
        ctx.get("historical") or {}
    ).get("known_period_matches"):
        title = "Candidate counterpart review"
    program = (
        f"program {_text(ctx['program'])}"
        if ctx.get("program")
        else "observing program"
    )
    if s["kind"] in ("transit", "single_dip"):
        observation = f"The fractional depth is {_ppm(s.get('depth'))} ppm. "
        if s.get("period_days"):
            observation += f"The trial period is {_text(s['period_days'])} d."
        else:
            observation += "The period is undetermined."
    else:
        if _unconstrained(s):
            observation = "The Einstein time and lens mass remain undetermined."
        else:
            observation = f"The trial lens model has an Einstein timescale of {_text(s.get('t_e_days'))} d. A lens mass is undetermined."
            if (s.get("vetting") or {}).get("timescale_status") == "threshold_overlap":
                observation += " The uncertainty overlaps the short-event threshold."
        if (s.get("vetting") or {}).get("status") == "unresolved_variability":
            observation += (
                " The data cannot distinguish this fit from other variability."
            )
    return f"""# Internal draft · {title} · {_text(src["source_id"])}

**{_LIMITS[meta["data_kind"]]}**

{assessment}

## Summary for review

We identified a signal in {_text(s.get("band") or s.get("primary_band"))} photometry.
{_position(src)}
The fitted center is {_time(s.get("epoch"))} {_text(meta["time_system"])}
and the model duration is {_text(s.get("duration_hours"))} h.
{observation} The search statistic is S/N {_text(s.get("snr"))}.
The host, astrophysical origin and novelty remain to be established.

## Evidence and next observations

See [the report](report.md) for uncertainties, coverage, diagnostics, catalog checks
and review flags. {_FOLLOW_UP[s["kind"]]}

## Required author review

- [ ] Confirm real observations, the time convention, product identifiers, calibrations,
      {program}, author list, contact and data-use terms.
- [ ] Verify detector artifacts, crowding, neighboring sources and independent extraction.
- [ ] Quantify completeness, trial factors, model alternatives and correlated noise.
- [ ] Check current literature, catalogs and public alerts. Document potential duplicates.
- [ ] Record independent review, follow-up data, uncertainty estimates and limits on interpretation.
- [ ] Cite data releases, software, funding and the originating survey teams. Consult the
      [Roman acknowledgement and citation guidance](https://roman-docs.stsci.edu/roman-acknowledgements-and-citation-guidelines).
- [ ] Select a suitable scientific venue and verify its current criteria. An exploratory
      signal alone does not meet the [NASA Exoplanet Archive inclusion criteria](https://exoplanetarchive.ipac.caltech.edu/docs/exoplanet_criteria.html).

No external submission was made.
"""
