"""Reversible human reviews, explicitly requested cross-checks and evidence."""

from __future__ import annotations

import logging
import math
import tempfile
from pathlib import Path

import numpy as np

from .assessment import assess
from .config import VERSION, utc_string, valid_csv
from .files import (
    RUN_ID,
    digest,
    encoded,
    file_sha,
    load_curve,
    lock,
    optional,
    read,
    record,
    result_id,
    save,
    save_curve,
    source_path,
    summary,
)
from .models import Source, json_safe
from .workspace import Conflict, DECISIONS, NON_SIGNALS, store_state

logger = logging.getLogger(__name__)
LENSES = {"microlensing", "short_lens"}


def extra(rev, rid):
    return optional(rev / "supplements" / f"{rid}.json", {})


def save_extra(path: Path, rid: str, changes: dict):
    rev, _, row = record(path, rid)
    with lock(rev / ".reviews"):
        old = extra(rev, rid)
        if "ogle" in changes and changes["ogle"]["catalog_sha256"] != digest(
            old.get("catalogs")
        ):
            raise Conflict(
                "The catalog association changed. Repeat the OGLE comparison."
            )
        if "refinement" in changes and changes["refinement"][
            "follow_up_sha256"
        ] != digest(old.get("follow_up")):
            raise Conflict(
                "Later measurements changed during fitting. Repeat the joint fit."
            )
        if old and any(k in old and changes[k] != old[k] for k in changes):
            save(rev / "history" / rid / (digest(old) + ".json"), old)
        # The historical association belongs to a particular catalog query.
        # A fresh query may change or invalidate the counterpart. The prior
        # measurements remain with their matching snapshot in the history.
        if "catalogs" in changes and changes["catalogs"] != old.get("catalogs"):
            old.pop("historical", None)
            old.pop("ogle", None)
        if "image_check" in changes and changes["image_check"] != old.get(
            "image_check"
        ):
            old.pop("paired_photometry", None)
        if "follow_up" in changes and changes["follow_up"] != old.get("follow_up"):
            old.pop("refinement", None)
        updated = {**old, **changes, "updated_at": utc_string()}
        save(rev / "supplements" / f"{rid}.json", updated, sync=True)
        statuses = optional(rev / "statuses.json", {})
        assessment = assess(
            updated.get("fit") or row["signal"],
            {
                **updated,
                "field_vetting": optional(rev / "field" / (rid + ".json")),
            },
        )
        statuses[rid] = {
            "catalog_status": (updated.get("catalogs") or {}).get("status"),
            "localization_status": (updated.get("localization") or {}).get("status"),
            "disposition": (assessment or {}).get("disposition"),
        }
        save(rev / "statuses.json", statuses)


def _review(path, rev, rid, payload):
    decision, note = payload.get("decision"), payload.get("note", "")
    if (
        not isinstance(decision, str)
        or decision not in DECISIONS
        or not isinstance(note, str)
        or len(note) > 4000
        or "\0" in note
    ):
        raise ValueError(
            "Choose a review decision and a note of at most 4,000 characters."
        )
    review = {"decision": decision, "note": note, "updated_at": utc_string()}
    with lock(rev / ".reviews"), lock(path / ".state"):
        decisions = optional(rev / "reviews.json", {})
        decisions[rid] = review
        with (rev / "review-history.jsonl").open("ab") as log:
            log.write(encoded({"id": rid, **review}) + b"\n")
        save(rev / "reviews.json", decisions, sync=True)
        count = sum(r["decision"] != "unreviewed" for r in decisions.values())
        state = read(path / "state.json")
        if int(rid[:6], 16) == state["revision"]:
            state["counts"]["reviewed"] = count
            store_state(path, state)
        done = optional(rev / "completed.json")
        if done:
            done["counts"]["reviewed"] = count
            save(rev / "completed.json", done)


def _parent_results(path, run, source_id):
    """Link to the exact original source, including a quiet baseline row."""
    check = run.get("field_refit")
    if not check:
        return None
    from .workspace import Workspace

    try:
        parent = Workspace(path.parent).path(check["run_id"])
        first = result_id(check["revision"], source_id, 0)
        _, data, _ = record(parent, first)
    except FileNotFoundError:
        return check
    matches = [
        {k: row["summary"][k] for k in ("id", "kind")}
        for row in data["results"]
        if row["summary"]["source_id"] == source_id
    ]
    return {**check, "original_results": matches}


def _data(path, rid):
    from .ogle import candidate
    from .reports import plot_kinds

    rev, source, row = record(path, rid)
    run = read(path / "state.json")
    original = row["signal"]
    values = extra(rev, rid)
    signal = values.get("fit") or original
    catalog = values.get("catalogs")
    decision = optional(rev / "reviews.json", {}).get(rid)
    brief = summary(row["summary"], decision, values)
    field = optional(rev / "field" / (rid + ".json"))
    assessment = assess(signal, {**values, "field_vetting": field})
    brief["disposition"] = (assessment or {}).get("disposition")
    brief["flags"] = list(
        dict.fromkeys([*brief["flags"], *(field or {}).get("flags", [])])
    )
    diagnostics = source["diagnostics"].copy()
    if "fit_diagnostics" in values:
        diagnostics["targeted_fit"] = values["fit_diagnostics"]
        diagnostics["original_signal"] = original
        if signal:
            brief.update(
                {
                    k: signal[k]
                    for k in ("epoch", "snr", "duration_hours")
                    if k in signal
                }
            )
            brief["flags"] = list(
                dict.fromkeys([*brief["flags"], *signal.get("flags", [])])
            )
    directory = (
        "variation-pixels"
        if (values.get("localization") or {}).get("stamp_kind") == "variation"
        else "pixels"
    )
    stamps = rev / directory / f"{rid}.npz"
    if not stamps.is_file():
        stamps = None
    details = {
        **brief,
        "signal": signal,
        "metadata": {
            **source["metadata"],
            "source": source["source"],
            "flux_kind": source["flux_kind"],
        },
        "diagnostics": diagnostics,
        "catalogs": catalog,
        "assessment": assessment,
        "field_vetting": field,
        "can_check_images": bool(
            signal
            and source["source"].get("ra_deg") is not None
            and read(path / "config.json").get("product") == "catalog"
        ),
        "image_check": values.get("image_check"),
        "target_origin": optional(path / "target-origin.json"),
        "field_refit": _parent_results(path, run, source["source"]["source_id"]),
        "paired_photometry": values.get("paired_photometry"),
        "localization": values.get("localization"),
        "follow_up": values.get("follow_up"),
        "refinement": values.get("refinement"),
        "calibration": values.get("calibration"),
        "historical": values.get("historical"),
        "can_check_ogle": bool(
            run["data_kind"] != "synthetic"
            and source["source"].get("ra_deg") is not None
            and candidate(catalog, original)
        ),
        "ogle": values.get("ogle"),
        "plots": plot_kinds(
            signal,
            stamps=stamps,
            historical=values.get("historical"),
            catalogs=catalog,
            ogle=values.get("ogle"),
        ),
        "revision": int(rid[:6], 16),
        "run_name": run["name"],
        "data_kind": run["data_kind"],
    }
    return rev, details, stamps


def _eclipse_checks(curve, signal, later):
    """Measure the limits separately from detection and the frozen forecast."""
    if not signal or signal["kind"] != "transit":
        return {}
    from .eclipse_limits import eclipse_limits

    measured = {"eclipse_limits": eclipse_limits(curve, signal)}
    if later is not None:
        measured["later_eclipse_limits"] = eclipse_limits(later, signal, later=True)
    return measured


def detail(path, rid):
    rev, details, _ = _data(path, rid)
    if details["kind"] == "transit":
        curve = load_curve(source_path(rev, rid[6:22]).with_suffix(".npz"))
        later = _later_curve(rev, rid, details.get("follow_up") or {})
        details.update(_eclipse_checks(curve, details["signal"], later))
    if details["catalogs"]:
        details["catalogs"].pop("snapshots", None)
    if details["historical"]:
        details["historical"].pop("snapshot", None)
    if details["ogle"]:
        details["ogle"].pop("samples", None)
    check = details.get("image_check")
    if check and RUN_ID.fullmatch(check["run_id"]):
        child = optional(path.parent / check["run_id"] / "state.json", {})
        check["state"] = child.get("state", "unavailable")
        check["progress"] = child.get("progress")
    activity = optional(path / "activities" / (rid + ".json"))
    if activity:
        details["activity"] = {k: v for k, v in activity.items() if k != "options"}
    return details


def artifact(path, rid, kind):
    from .reports import evidence_zip, render_plot

    rev, result, stamps = _data(path, rid)
    if kind is not None and kind not in result["plots"]:
        raise ValueError("Plot unavailable.")
    run = read(path / "state.json")
    config = read(path / "config.json")
    curve = load_curve(source_path(rev, rid[6:22]).with_suffix(".npz"))
    context = {
        k: result[k]
        for k in (
            "data_kind",
            "revision",
            "diagnostics",
            "catalogs",
            "localization",
            "review",
            "follow_up",
            "refinement",
            "calibration",
            "historical",
            "ogle",
            "assessment",
            "field_vetting",
            "paired_photometry",
            "target_origin",
            "field_refit",
        )
    }
    context.update(
        run_id=run["id"],
        program=config.get("program"),
        config=config,
        mode=run["mode"],
        version=VERSION,
        result_id=rid,
        warnings=optional(rev / "warnings.json", []),
        created_at=run["created_at"],
        updated_at=run["updated_at"],
        status=result["kind"],
    )
    if kind is not None:
        return render_plot(
            curve, result["signal"], kind=kind, context=context, stamps=stamps
        )
    manifest = read(rev / "manifest.json")
    provenance = read(rev / "provenance.json")
    provenance["manifest"] = manifest
    context["provenance"] = provenance
    review_log = rev / "review-history.jsonl"
    if review_log.is_file():
        import json

        with lock(rev / ".reviews"):
            context["review"]["history"] = [
                r
                for line in review_log.read_bytes().splitlines()
                if (r := json.loads(line))["id"] == rid
            ]
    later = _later_curve(rev, rid, result.get("follow_up") or {})
    context.update(_eclipse_checks(curve, result["signal"], later))
    return evidence_zip(
        curve,
        result["signal"],
        context=context,
        stamps=stamps,
        follow_curve=later,
    )


def _later_curve(rev, rid, follow):
    if follow.get("measurement_key"):
        return load_curve(rev / "followup" / (follow["measurement_key"] + ".npz"))
    if follow.get("new_revision"):
        other = rev.parent / f"r{follow['new_revision']:06x}"
        return load_curve(source_path(other, rid[6:22]).with_suffix(".npz"))
    return None


def _refine(rev, rid, signal):
    """Fit the original data plus strictly later points after a frozen test."""
    from .ingest import merge_curves
    from .transit import TransitConfig, refine_transit

    follow = extra(rev, rid).get("follow_up") or {}
    if signal.get("kind") != "transit" or follow.get("status") != "measured":
        raise ValueError(
            "Test a periodic signal on a later covered event before refining it."
        )
    baseline = load_curve(source_path(rev, rid[6:22]).with_suffix(".npz"))
    later = _later_curve(rev, rid, follow)
    if later is None:
        raise ValueError("Saved follow-up measurements are unavailable.")
    after = (later.time - later.exposure_s / 172800.0 > signal["baseline_end"]) & (
        later.band == signal["band"]
    )
    before = (baseline.time <= signal["baseline_end"]) & (
        baseline.band == signal["band"]
    )
    if not np.any(after & later.valid):
        raise ValueError("No later usable measurements in the discovery band.")
    original, additional = baseline.subset(before), later.subset(after)
    # A refit must retain the same physical system and flux scale. Masking of
    # other signals is precisely the mask frozen during the discovery search.
    from dataclasses import replace
    from .transit_data import select_samples, signal_window

    combined = merge_curves([replace(c, extras={}) for c in (original, additional)])
    if signal.get("previous_windows"):
        cleaned = combined.valid.copy()
        subset, _ = select_samples(combined, signal["band"], strict=True)
        for prior in signal["previous_windows"]:
            masked = signal_window(subset, prior)
            cleaned[subset.index[masked]] = False
        combined = combined.subset(cleaned)
    cfg = TransitConfig(**signal["search_config"])
    reply = refine_transit(combined, signal, config=cfg)
    result = (reply["signals"] or [None])[0]
    return {
        "status": "fitted" if result else "unresolved",
        "original_period_days": signal["period_days"],
        "original_epoch": signal["epoch"],
        "original_cutoff": signal["baseline_end"],
        "discovery_points": int(original.valid.sum()),
        "later_points": int(additional.valid.sum()),
        "follow_up_sha256": digest(follow),
        "checked_at": utc_string(),
        "diagnostics": reply["diagnostics"],
        "signal": result,
        "flags": [
            "Joint estimates reuse the later measurements. Test the revised prediction with further independent data.",
            *((result or {}).get("flags") or []),
        ],
    }


def _catalogs(path, source, signal, opts, *, online, refresh=False):
    from .catalogs import check_catalogs, load_snapshot

    snapshots = [load_snapshot(Path(name)) for name in opts.get("snapshots", [])]
    return check_catalogs(
        source,
        signal,
        online=online and not opts.get("offline", False),
        cache_dir=path / "catalogs",
        snapshots=snapshots,
        refresh=refresh,
    )


def _follow_up(rev, source, signal, text):
    from .ingest import iter_curves
    from .transit import check_predictions

    if signal["kind"] not in LENSES | {"transit"}:
        raise ValueError("A periodic transit or a fitted lens is required.")
    if not isinstance(text, str):
        raise ValueError("Provide a new light curve CSV.")
    with tempfile.NamedTemporaryFile(dir=rev, suffix=".csv", mode="wb") as fh:
        fh.write(valid_csv(text, 8 * 1024**2).encode())
        fh.flush()
        curves = list(
            iter_curves(Path(fh.name), csv_only=True, max_sources=1, max_rows=250000)
        )
        key = file_sha(Path(fh.name))
    if len(curves) != 1 or curves[0].source_id != source.source_id:
        raise ValueError("The new data must contain the same source ID.")
    curve = curves[0]
    if curve.time_system != signal["time_system"] or (
        signal.get("band") and signal["band"] not in curve.band
    ):
        raise ValueError(
            "Use the same time standard and detection filter for the prediction test."
        )
    if source.ra_deg is not None and curve.source.ra_deg is not None:
        from astropy.coordinates import angular_separation

        degrees = (
            source.ra_deg,
            source.dec_deg,
            curve.source.ra_deg,
            curve.source.dec_deg,
        )
        if np.rad2deg(angular_separation(*np.deg2rad(degrees))) * 3600 > 1.0:
            raise ValueError(
                "The new source position differs by over one arcsecond. Reconcile coordinates before testing."
            )
    if signal["kind"] in LENSES:
        from .microlens_forecast import check_lens_prediction

        result = check_lens_prediction(curve, signal)
    else:
        result = check_predictions(curve, signal)
    save_curve(rev / "followup" / (key + ".npz"), curve)
    return {**result, "measurement_key": key, "checked_at": utc_string()}


def _fit(curve, signal, payload, cfg, local):
    from .analysis import settings
    from .lensing import fit_lens

    if signal["kind"] not in LENSES:
        raise ValueError("A microlensing signal is required.")
    options = {k: v for k, v in payload.items() if k != "action"}
    for k, v in options.items():
        if k == "binary" and type(v) is bool:
            continue
        if (
            k not in ("epoch", "u0", "t_e_days", "anomaly_epoch")
            or type(v) not in (float, int)
            or not math.isfinite(v)
        ):
            raise ValueError("Invalid lens fit option.")
    for key in ("epoch", "u0", "t_e_days"):
        if signal.get(key) is not None:
            options.setdefault(key, signal[key])
    result = fit_lens(curve, **options, config=settings(cfg, local)[1])
    return {
        "fit": result["signals"][0] if result["signals"] else None,
        "fit_diagnostics": {
            **result["diagnostics"],
            "options": options,
            "evaluated_at": utc_string(),
        },
    }


def update(ws, path, rid, payload, *, progress=None):
    if not isinstance(payload, dict):
        raise ValueError("Expected a result action.")
    action = payload.get("action")
    fields = {
        "review": {"decision", "note"},
        "catalogs": set(),
        "historical": set(),
        "ogle": set(),
        "refine": set(),
        "follow_up": {"light_curve_csv"},
        "calibrate": set() if ws.hosted else {"trials", "seed", "block_days"},
        "fit": {"anomaly_epoch"}
        if ws.hosted
        else {"epoch", "u0", "t_e_days", "anomaly_epoch", "binary"},
    }
    if (
        not isinstance(action, str)
        or action not in fields
        or set(payload) - {"action"} - fields[action]
    ):
        raise ValueError("Unknown result action or option.")
    rev, data, row = record(path, rid)
    if action == "review":
        _review(path, rev, rid, payload)
    else:
        signal = row["signal"]
        if signal is None:
            raise ValueError("This search has no detected signal.")
        with lock(rev / f".additional-{rid}", wait=False) as acquired:
            if not acquired:
                raise Conflict("Another measurement is in progress for this result.")
            local = ws.options(path)
            source = Source(**data["source"])
            if action == "catalogs":
                if (
                    source.ra_deg is None
                    or read(path / "state.json")["data_kind"] == "synthetic"
                ):
                    raise ValueError("Catalog queries require actual sky coordinates.")
                changes = {
                    "catalogs": _catalogs(
                        path,
                        source,
                        extra(rev, rid).get("fit") or signal,
                        local,
                        online=True,
                        refresh=True,
                    )
                }
            elif action == "ogle":
                from .ogle import check_ogle

                catalogs = extra(rev, rid).get("catalogs")
                if (
                    not catalogs
                    or source.ra_deg is None
                    or read(path / "state.json")["data_kind"] == "synthetic"
                ):
                    raise ValueError(
                        "Check an observed source against public catalogs first."
                    )
                curve = load_curve(source_path(rev, rid[6:22]).with_suffix(".npz"))
                changes = {
                    "ogle": check_ogle(
                        curve,
                        signal,
                        catalogs,
                        cache_dir=path / "catalogs",
                        online=not local.get("offline", False),
                    )
                }
            elif action == "historical":
                from .historical import check_history

                catalogs = extra(rev, rid).get("catalogs")
                if (
                    not catalogs
                    or source.ra_deg is None
                    or read(path / "state.json")["data_kind"] == "synthetic"
                ):
                    raise ValueError(
                        "Check an observational star against public catalogs first."
                    )
                changes = {
                    "historical": check_history(
                        source,
                        catalogs,
                        cache_dir=path / "catalogs",
                        online=not local.get("offline", False),
                    )
                }
            elif action == "refine":
                changes = {"refinement": _refine(rev, rid, signal)}
            elif action == "calibrate":
                from .transit import calibrate_transit

                if signal["kind"] != "transit":
                    raise ValueError("A measured transit period is required.")
                curve = load_curve(source_path(rev, rid[6:22]).with_suffix(".npz"))
                changes = {
                    "calibration": calibrate_transit(
                        curve,
                        signal,
                        trials=payload.get("trials", 39 if ws.hosted else 99),
                        seed=payload.get("seed", 1420),
                        block_days=payload.get("block_days"),
                        progress=progress,
                    )
                }
            elif action == "fit":
                curve = load_curve(source_path(rev, rid[6:22]).with_suffix(".npz"))
                changes = _fit(
                    curve, signal, payload, read(path / "config.json"), local
                )
            else:
                changes = {
                    "follow_up": _follow_up(
                        rev, source, signal, payload.get("light_curve_csv")
                    )
                }
            save_extra(path, rid, json_safe(changes))
    return detail(path, rid)


def _localize(job, rid, signal, *, save_stamp=True):
    from .photometry import localize

    curve = load_curve(source_path(job.rev, rid[6:22]).with_suffix(".npz"))
    if curve.exposure_id is None:
        return {"status": "unresolved", "reason": "Missing exposure identifiers."}
    bright = signal["kind"] in LENSES
    band = signal.get("band") or signal.get("primary_band")
    usable = curve.valid.copy()
    if band:
        usable &= curve.band == band
    distance = curve.time - signal["epoch"]
    period = signal.get("period_days")
    if period:
        distance -= period * np.rint(distance / period)
    half = signal["duration_hours"] / 48
    span = np.abs(distance)
    inside = usable & (span <= half)
    reference = usable & (
        span > max(2 * half, 2 * (signal.get("t_e_days") or 0.0) if bright else 0.0)
    )
    result = localize(
        job.measurements,
        curve.source_id,
        curve.exposure_id[inside].tolist(),
        curve.exposure_id[reference].tolist(),
        brightening=bright,
        save_to=job.rev / "pixels" / f"{rid}.npz" if save_stamp else None,
    )
    if (
        bright
        and result.get("status") == "unresolved"
        and not result.get("pair_count")
        and not reference.any()
        and usable.sum() >= 12
    ):
        from .partial_localization import localize_change

        target = job.rev / "variation-pixels" / f"{rid}.npz" if save_stamp else None
        change = localize_change(job.measurements, curve, signal, save_to=target)
        result["variation"] = change
        if target and target.is_file() and change.get("pair_count"):
            result["stamp_kind"] = "variation"
    return result


def enrich(job, rows):
    """Bound automated remote checks to the highest-S/N ten actionable signals."""
    selections = [row for row in rows if row["kind"] not in NON_SIGNALS]
    catalogs = job.cfg["catalog_checks"] or job.local.get("snapshots")
    checked = 0
    for i, row in enumerate(selections):
        job.check()
        rid = row["id"]
        if not job.measurements and (not catalogs or checked >= 10):
            break
        job.progress(
            "vetting",
            f"Reviewing evidence for {row['source_id']}.",
            90 + int(9 * i / len(selections)),
        )
        _, data, entry = record(job.path, rid)
        signal = entry["signal"]
        saved = extra(job.rev, rid)
        changes = {}
        if job.measurements and "localization" not in saved:
            try:
                changes["localization"] = _localize(job, rid, signal)
            except (ArithmeticError, ValueError, RuntimeError) as exc:
                logger.warning("Localization unavailable", exc_info=exc)
                changes["localization"] = {
                    "status": "unresolved",
                    "reason": "Image comparison failed. Inspect the individual frames.",
                }
                job.warn("Some image comparisons did not complete.")
        if (
            catalogs
            and checked < 10
            and row["ra_deg"] is not None
            and job.state["data_kind"] != "synthetic"
        ):
            checked += 1
            if "catalogs" not in saved:
                try:
                    changes["catalogs"] = _catalogs(
                        job.path,
                        Source(**data["source"]),
                        signal,
                        job.local,
                        online=job.cfg["catalog_checks"],
                    )
                except (ValueError, OSError, RuntimeError) as exc:
                    logger.warning(
                        "Additional catalog checks unavailable", exc_info=exc
                    )
                    changes["catalogs"] = {
                        "status": "incomplete",
                        "coverage": "none",
                        "flags": ["Catalog query or supplied snapshot unavailable."],
                    }
                if changes["catalogs"].get("coverage") != "complete":
                    job.warn(
                        "Some catalog checks are incomplete. See the individual coverage records."
                    )
        if changes:
            save_extra(job.path, rid, changes)
    if catalogs and len(selections) > 10:
        job.warn(
            "Automatic catalog checks stop after the ten highest-S/N signals with sky positions."
        )
