"""On-demand Roman diagnostics and per-source portable review bundles.

The web application supplies owner-scoped, reportable context. Stamps are
internal localization products. Nothing here contacts catalogs or publishers.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import platform
import re
import tempfile
import zipfile
from importlib import metadata
from pathlib import Path

import numpy as np

from . import finding_chart, report_text
from .models import LightCurve, json_safe

_SCHEMA = "roman-evidence-v1"
_TRANSITS = ("transit", "single_dip")
_LENSES = ("microlensing", "short_lens")
_CONTEXT_KEYS = {
    "data_kind",
    "program",
    "run_id",
    "version",
    "revision",
    "mode",
    "result_id",
    "config",
    "diagnostics",
    "calibration",
    "provenance",
    "catalogs",
    "historical",
    "ogle",
    "refinement",
    "field_vetting",
    "assessment",
    "eclipse_limits",
    "later_eclipse_limits",
    "paired_photometry",
    "target_origin",
    "field_refit",
    "localization",
    "review",
    "follow_up",
    "benchmark",
    "warnings",
    "created_at",
    "updated_at",
    "status",
    "error",
}
_PRIVATE = re.compile(
    r"password|passwd|secret|credential|token|cookie|session|authorization|api.?key|"
    r"private.?key|light_curve_csv|sources_csv|(^|_)(path|directory|cache_dir|user_id|owner_id|headers|auth)$",
    re.I,
)
_STAMPS = ("reference", "difference", "error")
_README = """# Roman evidence bundle

This is a private snapshot for independent human review. It performs no submission.
See report.md for interpretation and caveats. Search outputs are hypotheses.
The optional submission-draft.md is an internal checklist.

## Verify and redraw

Extract into a new directory. Inspect the scripts before running them. Only use
bundles from a trusted source. SHA-256 detects changes relative to manifest.json.
It does not authenticate the sender. Python 3.11+ can check the files offline.

    python replay.py --verify-only

For figures install NumPy and Matplotlib in an isolated environment. The recorded
versions are in versions.json and the two pinned packages in requirements.txt.

    python replay.py --out replayed
    python replay.py --out print --dpi 300

Replay uses the archived samples and model values. It does not repeat extraction,
refit a model, query current catalogs, reproduce search selection, or calibrate
false positives. PNG bytes can vary across platforms and software versions.

## Files and conventions

- metadata.json holds source and curve metadata, time system, signal or null,
  configuration, diagnostics and available provenance and review history.
  Catalog snapshots, where provided, are under context.catalogs.snapshots.
- input.csv lists original measurements in native flux units and absolute days.
  Exposure is in seconds. Nonzero quality rejects a row. Blank means unavailable.
  A leading apostrophe protects formula-like text in CSV exports. Use curve.npz
  and metadata.json for exact strings, missing numeric values and data types.
- curve.npz retains all input vectors, quality and the input validity mask.
  Additional vectors use the extra_columns mapping in metadata.json.
  The header vector stores a UTF-8 JSON description of the curve.
  Use numpy.load with allow_pickle=False for every NPZ file.
- Optional follow-up.npz and follow-up.csv preserve a separate upload or revision.
  Its header records the source, time convention and flux units independently.
  Only later eligible exposures can test a frozen prediction. Use the matching
  worker version's files.load_curve with transit.check_predictions for a periodic
  dip or microlens_forecast.check_lens_prediction for a lens to repeat the test.
- If a model is available, analysis.npz and analysis.csv contain the plotted
  samples and models. The zero-based index points into curve.npz. Transit flux,
  model and error are detrended fractions about unity. Trend is in native units.
  Lens fits use signal.flux_kind and effective per-band errors. The optional
  binary and parallax columns are alternative models. The residual is (flux − model) / error.
- Optional field.csv and field.png show the positions used in a retained catalog
  check, relative to the requested target. Some reports can describe the same
  star. Marker sizes do not encode photometry or astrometric precision. Proper
  motions are used only where available. The central cross marks the requested
  target. When available the image offset is measured relative to that target.
- Optional pixels.npz holds the reference, signed event difference and uncertainty
  on a target-centered grid. Positive denotes a dimming for dip searches and a
  brightening for lens searches. Orientation is in detector pixels.
  If context.localization.stamp_kind is variation, the image compares
  predicted brighter and fainter samples from the observed partial event.
  The fainter sample is not an independent baseline.
- Optional history.npz, history.csv and history-groups.csv contain the accepted
  VIRAC2 Ks measurements and the groups used for the period scan. Dates remain
  MJD as published. Phase zero is the first accepted historical measurement.
  See history_plot in metadata.json for the period choices. A comparison with
  a published binary period tests a hypothesis about a nearby object. It cannot
  establish the counterpart or register event phases between surveys.
- OGLE-IV I-band timing summaries, where available, are in ogle-seasons.csv,
  ogle-backtests.csv and ogle-models.csv. ogle-samples.csv contains Roman
  measurements and template predictions, all divided by the Roman median, at
  BJD_TDB sample times. The catalog model uses the saved VizieR ephemeris
  (J/AcA/66/405/ecl). The OGLE optical light curve is not redistributed.
  Replay uses the comparison stored under context.ogle. This is a check for
  possible blending. The counterpart remains unverified. Credit goes to OGLE,
  [Soszyński et al. (2016), Acta Astron. 66, 405](https://acta.astrouw.edu.pl/Vol66/n4/a_66_4_1.html).
- Event, alias, prediction, anomaly and catalog CSV tables are supplied when
  available. Transit depths there are fractions. Times retain the input time
  system. Missing, unresolved or ambiguous windows require independent timing.
- Shared exposure tests and matching event windows appear in field-exposures.csv
  and field-ephemerides.csv when available. These are screening checks. Review
  the coverage, assumptions and limitations in report.md and metadata.json.
- context.paired_photometry compares catalog and image reductions of the same
  exposures. Its signed fractional excursions are positive toward the event.
  Shared photons preclude treating the comparison as independent confirmation.
- Plot intervals and uncertainties are descriptive. Weighted bins assume
  independent errors. Inspect the full arrays for covariance, gaps and aliases.
- manifest.json covers every other bundle file. LICENSE applies to the included
  Python helpers. Input data and catalog rights remain with their providers.
"""


def _clean(value):
    """Defense in depth for metadata. Callers must supply publishable values only."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if not _PRIVATE.search(k)}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, str):
        if value.startswith(("/", "~/", "file://")) or re.match(
            r"^[A-Za-z]:[\\/]", value
        ):
            return "[local path omitted]"
        if re.match(r"(?i)^https?://", value):
            value = re.sub(r"(?i)^(https?://)[^/]*@", r"\1", value)
            if re.search(
                r"(?i)[?&][^=&]*(key|pass|token|signature|credential|secret|auth)=",
                value,
            ):
                value = value.split("?", 1)[0]
    return value


def _origin(curve, ctx):
    tags = (ctx, curve.metadata, curve.source.metadata, ctx.get("config") or {})
    kinds = {item.get("data_kind") for item in tags}
    if "synthetic" in kinds or any(
        item.get("synthetic")
        or item.get("injected")
        or item.get("mode") in ("demo", "benchmark")
        for item in tags
    ):
        return "synthetic"
    if "commissioning" in kinds or any(
        str(item.get("program")) in ("1018", "1054")
        or item.get("mode") == "commissioning"
        for item in tags
    ):
        return "commissioning"
    if "imported" in kinds or ctx.get("mode") == "upload":
        return "imported"
    return "science" if "science" in kinds else "unknown"


def _ogle_record(record):
    """Export only derived optical summaries and the Roman comparison samples."""
    if not isinstance(record, dict):
        return None

    def select(row, names):
        return {
            k: row[k]
            for k in names.split()
            if k in row
            and (row[k] is None or isinstance(row[k], (str, int, float, np.generic)))
        }

    result = select(
        record,
        "status name period_days epoch_hjd separation_arcsec band url sha256 rows used reason "
        "checked_at catalog_sha256 ogle_band available_observations online anchor_hjd first_hjd last_hjd "
        "selected_model observations visits template_bins minimum_bin_support roman_median_flux rms_fraction constant_omitted_rms_fraction "
        "linear_omitted_rms_fraction quadratic_omitted_rms_fraction",
    )
    for key in ("limitations", "citations"):
        if isinstance(record.get(key), list):
            result[key] = [item for item in record[key] if isinstance(item, str)]
    for key, columns in {
        "seasons": "year median_hjd n primary_phase offset_minutes",
        "backtests": "year last_training_year",
        "models": "method phase_shift offset_minutes median_backtest_error_minutes pearson omitted_visit_rms_fraction template_rms_fraction scale intercept",
        "samples": "time observed error predicted catalog_prediction visit exposure_id exposure_s",
    }.items():
        if not isinstance(record.get(key), list):
            continue
        rows = []
        for entry in record[key]:
            if not isinstance(entry, dict):
                continue
            row = select(entry, columns)
            errors = entry.get("absolute_error_minutes")
            if key == "backtests" and isinstance(errors, dict):
                row["absolute_error_minutes"] = select(
                    errors, "catalog linear quadratic recent_linear"
                )
            if row:
                rows.append(row)
        result[key] = rows
    return result


def _ogle_available(record):
    if not isinstance(record, dict) or record.get("status") != "compared":
        return False
    samples = record.get("samples")
    return (
        isinstance(samples, list)
        and bool(samples)
        and all(
            isinstance(row, dict)
            and all(
                _finite(row.get(k)) for k in ("time", "observed", "error", "predicted")
            )
            and row["error"] > 0
            for row in samples
        )
    )


def _meta(curve, signal, context, *, plotting=False):
    if signal is not None:
        if signal.get("kind") not in _TRANSITS + _LENSES:
            raise ValueError("Unknown Roman signal type.")
        if signal.get("source_id", curve.source_id) != curve.source_id:
            raise ValueError("This signal belongs to another source.")
        if signal.get("time_system", curve.time_system) != curve.time_system:
            raise ValueError("Signal and measurements use different time systems.")
    ctx = context or {}
    keys = ("localization",) if plotting else _CONTEXT_KEYS
    result = {
        "schema": _SCHEMA,
        "data_kind": _origin(curve, ctx),
        "source": curve.source,
        "time_system": curve.time_system,
        "flux_kind": curve.flux_kind,
        "metadata": curve.metadata,
        "signal": signal,
        "extra_columns": {f"x{i}": key for i, key in enumerate(sorted(curve.extras))},
        "context": {k: ctx[k] for k in keys if k in ctx},
    }
    if "ogle" in result["context"]:
        result["context"]["ogle"] = _ogle_record(ctx["ogle"])
    result = json_safe(result)
    # Input identifiers are opaque and can look like paths. Keep them exact.
    for key in ("metadata", "context"):
        result[key] = _clean(result[key])
    result["source"]["metadata"] = _clean(result["source"]["metadata"])
    return result


def _arrays(curve, meta):
    keys = (
        "time",
        "flux",
        "error",
        "band",
        "exposure_s",
        "quality",
        "reference_flux",
        "exposure_id",
        "valid",
    )
    arrays = {k: getattr(curve, k) for k in keys if getattr(curve, k) is not None}
    arrays.update(
        {field: curve.extras[name] for field, name in meta["extra_columns"].items()}
    )
    return arrays


def _curve_npz(arrays, meta):
    """Match files.load_curve so the bundle can be used directly for a repeat analysis."""
    header = {
        key: meta[key] for key in ("source", "time_system", "flux_kind", "metadata")
    }
    header["columns"] = list(meta["extra_columns"].values())
    return _npz({**arrays, "header": np.frombuffer(_json(header), dtype=np.uint8)})


def _analysis(curve, meta):
    signal = meta["signal"]
    if not signal:
        return {}
    try:
        if signal["kind"] in _TRANSITS:
            from .transit import transit_series

            series = transit_series(curve, signal)
            series["band"] = curve.band[series["index"]]
        else:
            from .lensing import lensing_series

            series = lensing_series(curve, signal)
        if not len(series["time"]) or not np.isfinite(series["model"]).any():
            raise ValueError("No fitted samples.")
        series["residual_sigma"] = (series["flux"] - series["model"]) / series["error"]
        for alternate in ("binary", "parallax"):
            if alternate in series:
                series[alternate + "_residual_sigma"] = (
                    series["flux"] - series[alternate]
                ) / series["error"]
        return series
    except (ValueError, RuntimeError, FloatingPointError, KeyError, ImportError) as exc:
        meta["model_note"] = (
            f"Model replay unavailable ({type(exc).__name__}). Overview shows input flux only."
        )
        return {}


def _history_vectors(record):
    """Use the historical search's own selection. Never fetch or substitute rows."""
    if not isinstance(record, dict) or not record.get("source_id"):
        return {}
    from .historical import history_series

    try:
        data = history_series(record)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return {}
    if not len(data["time_mjd"]):
        return {}
    for key, vector in (("samples", "time_mjd"), ("groups", "grouped_time_mjd")):
        if record.get(key) is not None and record[key] != len(data[vector]):
            return {}
    return data


def _finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and np.isfinite(value)
    )


def _comparison(history, catalogs):
    """Prefer a period-screen match. Proximity alone supplies a comparison only."""
    for records, key in (
        (history.get("known_period_matches"), "catalog_period_days"),
        (catalogs.get("matches"), "period_days"),
    ):
        candidates = [
            row
            for row in records or []
            if isinstance(row, dict)
            and row.get("classification") == "eclipsing_binary"
            and _finite(row.get(key))
            and row[key] > 0
        ]
        if candidates:
            nearest = min(
                candidates,
                key=lambda row: row["separation_arcsec"]
                if _finite(row.get("separation_arcsec"))
                else np.inf,
            )
            return {
                "name": nearest.get("name"),
                "catalog": nearest.get("catalog"),
                "period_days": nearest[key],
                "separation_arcsec": nearest.get("separation_arcsec"),
                "period_match": key == "catalog_period_days",
            }
    return None


def _history(meta, context):
    record = (context or {}).get("historical")
    data = _history_vectors(record)
    if not data:
        if isinstance(record, dict) and record.get("samples"):
            meta["history_note"] = (
                "Historical samples could not be reconstructed from the supplied snapshot. "
                "Verify the source identifier, completeness and accepted row counts before interpretation."
            )
        return {}
    # No Roman timestamp, catalog epoch or inferred time-scale conversion enters a fold.
    origin = float(data["time_mjd"][0])
    measured = record.get("period_days")
    binary = _comparison(record, context.get("catalogs") or {})
    spec = {
        "source_id": record["source_id"],
        "association": record.get("association"),
        "origin_mjd": origin,
        "time_system": "MJD as published",
        "comparison": binary,
        "measured_period_days": measured
        if _finite(measured) and measured > 0
        else None,
    }
    meta["history_plot"] = json_safe(spec)
    for name, period in (
        ("measured_phase", spec["measured_period_days"]),
        ("binary_phase", binary and binary["period_days"]),
    ):
        if period:
            for prefix in ("", "grouped_"):
                data[prefix + name] = (
                    np.remainder(data[prefix + "time_mjd"] - origin, period) / period
                )
    return data


def plot_kinds(
    signal: dict | None = None,
    *,
    stamps=None,
    historical=None,
    catalogs=None,
    ogle=None,
) -> list[str]:
    """The complete set of plot identifiers accepted for this result."""
    kinds = ["overview"]
    if signal:
        if signal["kind"] in _TRANSITS:
            kinds.append("events")
        elif signal["kind"] in _LENSES:
            kinds.append("residuals")
    if stamps is not None and (
        set(_STAMPS) <= stamps.keys()
        if isinstance(stamps, dict)
        else Path(stamps).is_file()
    ):
        kinds.append("pixels")
    if _history_vectors(historical):
        kinds.append("history")
    if finding_chart.available(catalogs):
        kinds.append("field")
    if _ogle_available(ogle):
        kinds.append("ogle")
    return kinds


def _pixels(stamps):
    def collect(data):
        fields = (*_STAMPS, "template") if "template" in data else _STAMPS
        return {k: np.asarray(data[k], dtype=float) for k in fields}

    if stamps is None:
        return {}
    if isinstance(stamps, dict):
        data = collect(stamps)
    else:
        with np.load(stamps, allow_pickle=False) as arrays:
            data = collect(arrays)
    shapes = {a.shape for a in data.values()}
    if len(shapes) != 1 or data["reference"].ndim != 2 or not data["reference"].size:
        raise ValueError("Localization requires three matching 2-D image stamps.")
    return data


def render_plot(
    curve: LightCurve,
    signal: dict | None = None,
    *,
    kind: str = "overview",
    context: dict | None = None,
    stamps: Path | dict | None = None,
) -> bytes:
    """Render only the requested diagnostic PNG without network or analysis jobs."""
    from .report_plot import render

    if kind == "ogle":
        record = (context or {}).get("ogle")
        if not _ogle_available(record):
            raise ValueError("No usable OGLE-IV comparison is available.")
        meta = _meta(curve, signal, context, plotting=True)
        meta["context"]["ogle"] = _clean(json_safe(_ogle_record(record)))
        return render(meta, {}, {}, kind)
    if kind == "field":
        meta = _meta(curve, signal, context, plotting=True)
        chart = finding_chart.prepare(context)
        if not chart:
            raise ValueError("No catalog positions are available.")
        meta["sky_map"] = _clean(chart)
        return render(meta, {}, {}, kind)
    if kind == "history":
        meta = _meta(curve, signal, context, plotting=True)
        history = _history(meta, context)
        if not history:
            raise ValueError("No accepted historical measurements are available.")
        return render(meta, {}, {}, kind, history=history)
    if kind not in plot_kinds(signal, stamps=stamps):
        raise ValueError("Plot unavailable for this Roman result.")
    meta = _meta(curve, signal, context, plotting=True)
    pixels = _pixels(stamps) if kind == "pixels" else {}
    series = {} if pixels else _analysis(curve, meta)
    return render(meta, _arrays(curve, meta), series, kind, pixels)


def report_markdown(
    curve: LightCurve, signal: dict | None = None, *, context: dict | None = None
) -> str:
    return report_text.report(_meta(curve, signal, context), curve)


def _json(value):
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        + "\n"
    ).encode()


def _npz(arrays):
    if any(a.dtype.hasobject for a in arrays.values()):
        raise ValueError("Evidence data cannot contain pickled objects.")
    out = io.BytesIO()
    np.savez(out, **arrays)
    return out.getvalue()


def _cell(value):
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not np.isfinite(value):
        return ""
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return value


def _csv(fields, rows):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(map(_cell, fields))
    for row in rows:
        writer.writerow(map(_cell, row))
    return out.getvalue().encode()


def _inputs(curve, meta):
    src = meta["source"]
    constants = {
        "source_id": src["source_id"],
        "time_system": curve.time_system,
        "flux_kind": curve.flux_kind,
        "ra_deg": src["ra_deg"],
        "dec_deg": src["dec_deg"],
        "flux_unit": meta["metadata"].get("flux_unit"),
        **{
            key: src["metadata"].get(key)
            for key in (
                "mass_solar",
                "radius_solar",
                "f146_mag",
                "ref_epoch",
                "pmra_masyr",
                "pmdec_masyr",
            )
        },
    }
    constants = {k: v for k, v in constants.items() if v is not None}
    vectors = {
        k: getattr(curve, k)
        for k in (
            "time",
            "band",
            "flux",
            "error",
            "exposure_s",
            "quality",
            "reference_flux",
            "exposure_id",
        )
        if getattr(curve, k) is not None
    }
    return _csv(
        [*constants, *vectors],
        ((*constants.values(), *r) for r in zip(*vectors.values())),
    )


def _tables(meta):
    signal = meta["signal"] or {}
    catalogs = meta["context"].get("catalogs") or {}
    historical = meta["context"].get("historical") or {}
    ogle = meta["context"].get("ogle") or {}
    forecasts = [
        {
            "year": row.get("year"),
            "last_training_year": row.get("last_training_year"),
            **{
                method + "_error_minutes": value
                for method, value in (row.get("absolute_error_minutes") or {}).items()
            },
        }
        for row in ogle.get("backtests") or []
    ]
    field = meta["context"].get("field_vetting") or {}
    shared = field.get("shared_exposures") or {}
    exposures = []
    for event in shared.get("events") or []:
        if not isinstance(event, dict):
            continue
        row = {
            key: value
            for key, value in event.items()
            if key not in ("window", "target_peak")
        }
        for test in ("window", "target_peak"):
            values = event.get(test)
            if isinstance(values, dict):
                row.update({f"{test}_{key}": value for key, value in values.items()})
        exposures.append(row)
    eclipse_rows = []
    for key in ("eclipse_limits", "later_eclipse_limits"):
        limits = meta["context"].get(key)
        if not limits:
            continue
        for name in ("secondary", "odd_even", "even", "odd"):
            eclipse_rows.append(
                {
                    "scope": limits.get("scope"),
                    "test": name,
                    "band": limits.get("band"),
                    "primary_depth": limits.get("primary_depth"),
                    **limits[name],
                }
            )
    groups = {
        **{
            key: signal.get(key)
            for key in ("events", "aliases", "predictions", "anomalies")
        },
        "bands": (signal.get("vetting") or {}).get("bands"),
        "eclipse-limits": eclipse_rows,
        "refined-predictions": (
            (meta["context"].get("refinement") or {}).get("signal") or {}
        ).get("predictions"),
        "field-exposures": exposures,
        "ogle-backtests": forecasts,
        **{f"ogle-{key}": ogle.get(key) for key in ("samples", "seasons", "models")},
        "field-ephemerides": (field.get("ephemerides") or {}).get("matches"),
        "follow_up_events": (meta["context"].get("follow_up") or {}).get("events"),
        "frozen_predictions": (meta["context"].get("diagnostics") or {}).get(
            "frozen_predictions"
        ),
        **{key: catalogs.get(key) for key in ("checks", "matches", "neighbors")},
        **{
            f"history-{key}": historical.get(key)
            for key in ("peaks", "aliases", "known_period_matches", "nearby_records")
        },
    }
    for name, rows in groups.items():
        if (
            rows
            and isinstance(rows, list)
            and all(isinstance(row, dict) for row in rows)
        ):
            keys = sorted(set().union(*(row.keys() for row in rows)))
            yield (
                f"{name}.csv",
                _csv(keys, ([row.get(k) for k in keys] for row in rows)),
            )


def _versions():
    versions = {"python": platform.python_version()}
    for package in (
        "numpy",
        "scipy",
        "astropy",
        "matplotlib",
        "photutils",
        "asdf",
        "roman-datamodels",
        "batman-package",
        "VBMicrolensing",
    ):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = None
    return versions


def _contents(curve, signal, context, stamps, follow_curve):
    from .report_plot import render

    meta = _meta(curve, signal, context)
    if follow_curve is not None:
        if (
            follow_curve.source_id != curve.source_id
            or follow_curve.time_system != curve.time_system
        ):
            raise ValueError("Follow-up requires the original source and time system.")
        revision = (meta["context"].get("follow_up") or {}).get("new_revision")
        origin = meta["data_kind"] if revision is not None else "imported"
        follow = _meta(follow_curve, None, {"data_kind": origin})
        meta["follow_curve"] = {
            **{
                k: follow[k]
                for k in (
                    "source",
                    "time_system",
                    "flux_kind",
                    "metadata",
                    "extra_columns",
                    "data_kind",
                )
            },
            "total": len(follow_curve.time),
            "valid": int(follow_curve.valid.sum()),
        }
    arrays = _arrays(curve, meta)
    series = _analysis(curve, meta)
    plots = plot_kinds(signal, stamps=stamps, ogle=meta["context"].get("ogle"))
    pixels = _pixels(stamps) if "pixels" in plots else {}
    history = _history(meta, meta["context"])
    if history:
        plots.append("history")
    chart = finding_chart.prepare(meta["context"])
    if chart:
        meta["sky_map"] = chart
        plots.append("field")
    here = Path(__file__).resolve()
    yield "README.md", _README.encode()
    yield "metadata.json", _json(meta)
    yield "report.md", report_text.report(meta, curve).encode()
    if signal:
        yield "submission-draft.md", report_text.draft(meta).encode()
    yield "curve.npz", _curve_npz(arrays, meta)
    yield "input.csv", _inputs(curve, meta)
    if follow_curve is not None:
        yield "follow-up.npz", _curve_npz(_arrays(follow_curve, follow), follow)
        yield "follow-up.csv", _inputs(follow_curve, follow)
    if series:
        yield "analysis.npz", _npz(series)
        yield "analysis.csv", _csv(list(series), zip(*series.values()))
    if pixels:
        yield "pixels.npz", _npz(pixels)
    if chart:
        columns = list(chart["points"][0])
        yield (
            "field.csv",
            _csv(columns, ([row[c] for c in columns] for row in chart["points"])),
        )
    if history:
        yield "history.npz", _npz(history)
        for name, prefix in (("history.csv", ""), ("history-groups.csv", "grouped_")):
            fields = {
                k.removeprefix(prefix): v
                for k, v in history.items()
                if k.startswith("grouped_") == bool(prefix)
            }
            yield name, _csv(list(fields), zip(*fields.values(), strict=True))
    yield from _tables(meta)
    for kind in plots:
        yield kind + ".png", render(meta, arrays, series, kind, pixels, history=history)
    versions = _versions()
    yield "versions.json", _json(versions)
    yield (
        "requirements.txt",
        "".join(f"{p}=={versions[p]}\n" for p in ("numpy", "matplotlib")).encode(),
    )
    yield "replay.py", here.with_name("report_replay.py").read_bytes()
    yield "report_plot.py", here.with_name("report_plot.py").read_bytes()
    yield "LICENSE", (here.parents[4] / "LICENSE").read_bytes()


def _archive(stream, curve, signal, context, stamps, follow_curve):
    hashes = {}
    with zipfile.ZipFile(stream, "w") as archive:

        def add(name, content):
            entry = zipfile.ZipInfo(name)
            entry.external_attr = 0o600 << 16
            archive.writestr(
                entry, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=5
            )

        for name, content in _contents(curve, signal, context, stamps, follow_curve):
            add(name, content)
            hashes[name] = {
                "sha256": hashlib.sha256(content).hexdigest(),
                "bytes": len(content),
            }
        add("manifest.json", _json({"schema": _SCHEMA, "files": hashes}))


def evidence_zip(
    curve: LightCurve,
    signal: dict | None = None,
    *,
    context: dict | None = None,
    stamps: Path | dict | None = None,
    follow_curve: LightCurve | None = None,
) -> bytes:
    """Build an in-memory evidence bundle for a signal or a null search."""
    stream = io.BytesIO()
    _archive(stream, curve, signal, context, stamps, follow_curve)
    return stream.getvalue()


def write_evidence(
    path: Path,
    curve: LightCurve,
    signal: dict | None = None,
    *,
    context: dict | None = None,
    stamps: Path | dict | None = None,
    follow_curve: LightCurve | None = None,
) -> Path:
    """Atomically install a private ZIP, preserving an old copy on failure."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            _archive(tmp, curve, signal, context, stamps, follow_curve)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return path
