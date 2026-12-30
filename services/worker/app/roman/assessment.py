"""Explain which signal to examine next, without assigning planet probabilities.

A signal always remains in the ledger, including when a diagnostic is missing,
the field is blended, or another group has reported an event at this position.
"""

from __future__ import annotations


def assess(signal: dict | None, context: dict | None = None) -> dict | None:
    if not signal:
        return None
    context = context or {}
    vet = signal.get("vetting") or {}
    catalogs = context.get("catalogs") or {}
    history = context.get("historical") or {}
    local = context.get("localization") or {}
    paired = context.get("paired_photometry") or {}
    field = context.get("field_vetting") or {}
    test = context.get("follow_up") or {}
    calibration = context.get("calibration") or {}
    lens = signal["kind"] in {"microlensing", "short_lens"}
    reasons, steps, checks = [], [], []
    dispositions = []

    def note(disposition, reason, step):
        dispositions.append(disposition)
        reasons.append(reason)
        steps.append(step)

    if paired:
        checks.append("Catalog and image extraction")
        if (
            paired.get("status") == "discrepant"
            or (paired.get("fixed_localization") or {}).get("status") == "off_target"
        ):
            note(
                "check_field",
                "The image check disagrees with the catalog signal or its source position.",
                "Compare raw pixel masks, the two light curves and nearby stars.",
            )
    if local:
        checks.append("Image localization")
        if local.get("status") == "off_target":
            note(
                "check_field",
                "The changing light is displaced from the selected position.",
                "Measure the neighboring sources separately and repeat the difference fit.",
            )
    variation = local.get("variation") or (paired.get("fixed_localization") or {}).get(
        "variation"
    )
    if variation:
        checks.append("Partial brightness change")
        if variation.get("status") == "off_target":
            note(
                "check_field",
                "The changing light in the sampled part of the fit is offset from the target.",
                "Inspect nearby stars and establish a separate baseline before interpreting this change.",
            )
    if field:
        checks.append("Comparison stars")
        if field.get("status") == "review":
            note(
                "check_field",
                "Other stars share an exposure feature or a similar ephemeris.",
                "Inspect the same detector region and compare uncorrected measurements.",
            )
    if catalogs:
        checks.append("Catalog search")
    if history:
        checks.append("Historical photometry")
    if (context.get("ogle") or {}).get("status") == "compared":
        checks.append("OGLE eclipse timing")
    matches = history.get("known_period_matches") or []
    if matches:
        nearest = min(
            matches,
            key=lambda item: (
                item.get("separation_arcsec") is None,
                item.get("separation_arcsec"),
            ),
        )
        name = nearest.get("name") or "A nearby catalog object"
        note(
            "counterpart",
            f"Historical photometry agrees with a period or harmonic of {name}.",
            "Resolve the variable source on the images and compare independent observing seasons.",
        )
    elif catalogs.get("status") == "matched":
        note(
            "counterpart",
            "A catalog object agrees in position and timing.",
            "Check existing reports for this event and any separate perturbations.",
        )
    elif catalogs.get("status") == "possible_match":
        note(
            "counterpart",
            "A possible catalog counterpart needs a position and timing check.",
            "Compare the source position, period aliases and observation times with the reported object.",
        )
    elif history.get("status") == "periodic_lead":
        note(
            "inconclusive",
            "Historical measurements show possible periodic variability.",
            "Inspect period aliases and confirm which star varies.",
        )
    if calibration.get("status") == "measured":
        checks.append("Block shuffles")
    if test.get("status") in {"measured", "evaluated"}:
        checks.append("Later measurements")
        if lens and (test.get("reduced_chi2") or 0) > 3:
            note(
                "inconclusive",
                "Later fluxes disagree with the fixed single-lens prediction at the quoted errors.",
                "Verify flux scaling and compare alternative models before revising the fit.",
            )
        elif not lens and abs(test.get("contrast_sigma") or 0) >= 3:
            note(
                "inconclusive",
                "The later event depths differ from the original estimate.",
                "Verify the timing and compare dilution and noise between the two series.",
            )
    if lens:
        ratio = (signal.get("binary_lens") or {}).get("mass_ratio_check")
        if ratio:
            checks.append("Binary mass ratio")
            if ratio.get("status") == "unconstrained":
                # Retain the priority of a time-sensitive rise or anomaly.
                reasons.append("The binary fit does not establish a mass ratio.")
                steps.append(
                    "Review the binary residuals, influential epochs and competing geometries."
                )
            else:
                steps.append(
                    "Test additional binary geometries and motion before adopting the local mass ratio."
                )
        if variation and variation.get("status") == "consistent":
            note(
                "inconclusive",
                "The partial change is near the target, but the event lacks a separate on-event and baseline comparison.",
                "Keep observing the source and measure its unmagnified brightness independently.",
            )
        shape = (paired.get("metrics") or {}).get("lens_shape") or {}
        if shape.get("geometry_tension"):
            note(
                "inconclusive",
                "The sampled brightness change exceeds the maximum for the original single-lens geometry with nonnegative blending.",
                "Check the baseline, alternate lens geometries and variable-star models.",
            )
        if vet.get("status") == "unresolved_variability":
            note(
                "inconclusive",
                "These measurements do not separate a lens from other variability.",
                "Extend the baseline and compare smooth variability with the lens fit.",
            )
        else:
            near = any(a.get("near_event") for a in signal.get("anomalies") or [])
            if near:
                note(
                    "anomaly",
                    "A localized deviation coincides with the fitted lens event.",
                    "Inspect the residuals, other bands and individual exposures. Compare binary-lens and two-source fits.",
                )
            elif signal.get("stage") == "rising":
                note(
                    "rising",
                    "The observed rise has no well-sampled peak yet.",
                    "Test the frozen prediction on the next data and inspect the first measurements after peak.",
                )
            elif vet.get("status") == "partial":
                note(
                    "inconclusive",
                    "Only part of the fitted lens profile is observed.",
                    "Obtain a longer baseline and test the forecast.",
                )
        if vet.get("weak_geometry"):
            note(
                "inconclusive",
                "The data allow substantially different crossing times at the same peak epoch."
                if (vet.get("geometry_test") or {}).get("factor_three_degenerate")
                else "The data leave the lens timescale and blending uncertain.",
                "Measure the unmagnified source independently and check the fit in each observing window.",
            )
    else:
        if (
            abs(vet.get("odd_even_sigma") or 0) >= 3.5
            or (vet.get("secondary_snr") or 0) >= 6
        ):
            note(
                "inconclusive",
                "The eclipse pattern needs a binary-star check.",
                "Compare alternating depths, secondary minima and the double-period solution.",
            )
        if signal.get("event_count", 0) < 3:
            note(
                "inconclusive",
                "Fewer than three separate dips have been measured.",
                "Test additional observations for recurrence and integer-cycle alternatives.",
            )
        if signal["kind"] == "transit" and not calibration:
            steps.append("Check the period search against shuffled observations.")
    if not reasons:
        reasons.append("The fitted signal needs independent review.")
        steps.append(
            "Compare the lens model with stellar variability and an independent baseline."
            if lens
            else "Test the saved ephemeris against new observations."
        )
    if local.get("status") not in {"consistent", "off_target"} and (
        paired.get("fixed_localization") or {}
    ).get("status") not in {"consistent", "off_target"}:
        steps.append("Verify the changing light on calibrated images.")
    if catalogs.get("coverage") != "complete":
        steps.append("Check missing catalogs, current alerts and publications.")
    return {
        "disposition": dispositions[0] if dispositions else "review",
        "reasons": list(dict.fromkeys(reasons)),
        "next_steps": list(dict.fromkeys(steps)),
        "applied_checks": checks,
    }
