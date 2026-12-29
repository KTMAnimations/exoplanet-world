"""Read-only paired sensitivity experiments on a published Roman revision."""

from __future__ import annotations

import hashlib
import platform
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .benchmark import _compact_signal, _fingerprint, _versions
from .benchmark_metrics import ALIASES, PERIOD_TOLERANCE, _rate, coverage, match
from .benchmark_signals import _altered_curve, inject
from .coverage import summarize as sampling_summary
from .files import (
    RUN_ID,
    digest,
    file_sha,
    load_curve,
    read,
    revision_dir,
    source_key,
    source_path,
)
from .lensing import LensConfig, search_lensing
from .models import json_safe
from .transit import TransitConfig, search_transits
from .transit_data import select_samples

DEFAULT_SCENARIOS = ("transit", "transit_shallow", "short_lens", "microlensing")
SCENARIOS = DEFAULT_SCENARIOS + (
    "transit_diluted",
    "transit_sparse",
    "faint_short_lens",
    "faint_lens",
    "binary_dip",
    "binary_bump",
)
_FAILURES = (
    ValueError,
    ArithmeticError,
    RuntimeError,
    np.linalg.LinAlgError,
    ImportError,
)


@dataclass(frozen=True)
class AuditConfig:
    sources: int = 16
    seed: int = 1420
    stratify: str = "none"
    scenarios: tuple[str, ...] = DEFAULT_SCENARIOS

    def __post_init__(self):
        if type(self.sources) is not int or self.sources < 1:
            raise ValueError("Select a positive number of sources.")
        if type(self.seed) is not int or not 0 <= self.seed < 2**64:
            raise ValueError("Use an unsigned 64-bit integer seed.")
        if self.stratify not in ("none", "precision"):
            raise ValueError("Stratification must be none or precision.")
        if (
            not isinstance(self.scenarios, (tuple, list))
            or not self.scenarios
            or any(s not in SCENARIOS for s in self.scenarios)
            or len(set(self.scenarios)) != len(self.scenarios)
        ):
            raise ValueError("Choose at least one distinct supported scenario.")
        object.__setattr__(self, "scenarios", tuple(self.scenarios))


def _revision(workspace, run_id, revision):
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid Roman run ID.")
    path = Path(workspace).expanduser().resolve(strict=True) / run_id
    if path.is_symlink() or not path.is_dir():
        raise ValueError("The requested Roman run is unavailable.")
    state = read(path / "state.json")
    latest = state["revision"]
    revision = latest if revision is None else revision
    if (
        state["id"] != run_id
        or type(revision) is not int
        or not 1 <= revision <= latest
    ):
        raise ValueError("Select an existing published revision.")
    rev = revision_dir(path, revision)
    if rev.is_symlink():
        raise ValueError("Select a local published revision.")
    saved = read(rev / "completed.json")
    if (
        saved["id"] != run_id
        or saved["revision"] != revision
        or saved["state"] not in ("complete", "waiting")
    ):
        raise ValueError("A completed, published revision is required.")
    keys = read(rev / "inventory.json")["keys"]
    if not keys or not isinstance(keys, list):
        raise ValueError("The selected revision has no saved source curves.")
    if len(set(keys)) != len(keys) or len(keys) != saved["counts"]["sources"]:
        raise ValueError("Source inventory is incomplete or contains duplicate keys.")
    provenance = read(rev / "provenance.json")
    search = provenance["search"]
    return (
        rev,
        saved,
        keys,
        provenance.get("software", {}),
        (TransitConfig(**search["transit"]), LensConfig(**search["lensing"])),
    )


def _read(rev, key):
    path = source_path(rev, key).with_suffix(".npz")
    if path.resolve(strict=True) != path:
        raise ValueError("Use original revision files without symbolic links.")
    curve = load_curve(path)
    if source_key(curve.source_id) != key:
        raise ValueError("The saved source identity disagrees with the inventory.")
    return curve


def _eligible(curve, searches):
    """Return a pre-search precision proxy or one exclusion reason."""
    if not curve.valid.any():
        return "no_valid_points"
    if curve.flux_kind == "difference" and curve.reference_flux is None:
        return "missing_reference"
    transit, lens = searches
    s, _ = select_samples(curve, transit.preferred_band)
    if len(s.time) < max(12, lens.min_points):
        return "too_few_primary_points"
    if np.ptp(s.time) > 1e6:
        return "unsupported_span"
    direct = curve.direct_flux
    valid = curve.valid & np.isfinite(direct)
    # The shared injector scales each usable filter by its native median.
    for b in np.unique(curve.band[valid]):
        level = np.median(direct[valid & (curve.band == b)])
        if not np.isfinite(level) or level <= 0:
            return "invalid_filter_baseline"
    baseline = np.median(s.raw)
    if not np.isfinite(baseline) or baseline <= 0:
        return "invalid_primary_baseline"
    precision = 1e6 * (np.median(s.error) / baseline)
    return float(precision) if np.isfinite(precision) else "invalid_precision"


def _number(*parts):
    return int.from_bytes(
        hashlib.blake2b(
            "/".join(map(str, parts)).encode(), digest_size=16, person=b"roman-audit-v1"
        ).digest(),
        "big",
    )


def _sample(rev, keys, searches, cfg, cancel):
    """Random priority sampling without replacement within each stratum."""
    eligible, exclusions = [], Counter()
    for key in keys:
        if cancel:
            cancel()
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            value = _eligible(_read(rev, key), searches)
        if isinstance(value, str):
            exclusions[value] += 1
        else:
            eligible.append((_number("priority", cfg.seed, key), key, value))
    n = len(eligible)
    limit = min(n, cfg.sources)
    strata = []
    selected = []
    if n:
        groups = min(4, n) if cfg.stratify == "precision" else 1
        if groups > 1:
            # Independent random ranks break ties without selecting on brightness.
            eligible.sort(key=lambda x: (x[2], _number("tie", cfg.seed, x[1])))
        # Randomized cumulative rounding gives equal marginal inclusion limit/n
        # even for incomplete quartiles and small requested samples.
        shift = _number("allocation", cfg.seed) % n
        for i in range(groups):
            lo, hi = i * n // groups, (i + 1) * n // groups
            take = (hi * limit + shift) // n - (lo * limit + shift) // n
            group = sorted(eligible[lo:hi])
            selected.extend((key, value, i + 1) for _, key, value in group[:take])
            strata.append(
                {
                    "stratum": i + 1,
                    "eligible": len(group),
                    "selected": take,
                    "min_error_ppm": min(x[2] for x in group),
                    "max_error_ppm": max(x[2] for x in group),
                }
            )
    return selected, {
        "inventory": len(keys),
        "eligible": n,
        "excluded": dict(exclusions),
        "requested": cfg.sources,
        "selected": len(selected),
        "strata": strata,
        "inclusion_probability": limit / n if n else None,
        "roster_sha256": digest(sorted(keys)),
    }


def _search(curve, searches, cancel):
    """Re-run both production branches and retain evidence of skipped grids."""
    signals, errors = [], {}
    periodic = "not_scanned"
    for name, fun, config in (
        ("transit", search_transits, searches[0]),
        ("lensing", search_lensing, searches[1]),
    ):
        if cancel:
            cancel()
        try:
            result = fun(curve, config=config)
            if name == "transit":
                passes = result["diagnostics"].get("passes", [])
                if any(
                    p.get("trial_periods") and not p.get("periodic_skipped")
                    for p in passes
                ):
                    periodic = "scanned"
                elif any(p.get("trial_periods") for p in passes):
                    periodic = "budget_exceeded"
            for signal in result["signals"]:
                if signal.get("time_system", curve.time_system) != curve.time_system:
                    raise ValueError("Inconsistent timestamp system.")
                compact = _compact_signal(signal)
                compact.pop("flags", None)
                signals.append(compact)
        except _FAILURES as exc:
            errors[name] = type(exc).__name__
    return {"signals": signals, "periodic_grid": periodic, "errors": errors}


def _geometry(curve, truth, searches):
    """Evaluate the truth before fitting, without borrowing support across bands."""
    transit, lens = searches
    if truth["family"] == "transit":
        w = coverage(curve, truth, transit.preferred_band)
        n = w["event_count"]
        if n == 0:
            w["reason"] = "partial_only" if w["in_event"] else "no_in_transit_samples"
        else:
            w["reason"] = {1: "one_event", 2: "two_events"}.get(n, "covered")
        w["within_period_limits"] = (
            transit.min_period_days <= truth["period_days"] <= transit.max_period_days
        )
        return w
    # Each qualifying band must independently support a resolved peak and wings.
    windows = []
    for b in np.unique(curve.band[curve.valid]):
        w = coverage(curve.subset(curve.band == b), truth)
        if w["unique_times"] < lens.min_points:
            continue
        w["band"] = str(b)
        w["covered"] = (
            w["in_event"] >= lens.min_event_points and min(w["before"], w["after"]) >= 3
        )
        if w["in_event"] < lens.min_event_points:
            w["reason"] = "sparse_peak" if w["in_event"] else "no_peak_samples"
        else:
            w["reason"] = "covered" if w["covered"] else "insufficient_wings"
        windows.append(w)
    return max(
        windows,
        key=lambda w: (
            w["covered"],
            w.get("anomaly_covered", False),
            w["in_event"],
            w["unique_times"],
        ),
    )


def _score(truth, window, original, trial):
    before = match(truth, window, original["signals"])
    after = match(truth, window, trial["signals"])
    confounded = before["class"] in ("strict", "alias", "few_events", "single_event")
    tag = after["class"]
    if not window["covered"]:
        outcome = "uncovered"
    elif not window.get("within_period_limits", True):
        outcome = "outside_period_limits"
    elif truth["family"] == "transit" and trial["periodic_grid"] != "scanned":
        outcome = "periodic_scan_skipped"
    elif confounded:
        outcome = "preexisting_match"
    elif tag == "strict":
        outcome = (
            "unresolved_lens"
            if truth["family"] == "lens"
            and after.get("vetting_status") not in ("candidate", "partial")
            else "recovered"
        )
    else:
        outcome = tag
    return {
        "baseline_match": before,
        "match": after,
        "confounded": confounded,
        "outcome": outcome,
        "testable": outcome
        not in (
            "uncovered",
            "outside_period_limits",
            "periodic_scan_skipped",
            "preexisting_match",
        ),
    }


def _trial(base, key, scenario, original, searches, cfg, cancel):
    # Keep a source's truth independent of the sample size and scenario order.
    index = _number("trial", key, scenario)
    row = {"index": str(index)}
    if original["errors"]:
        return {**row, "status": "original_failed"}
    try:
        curve, truth = inject(
            base, scenario, seed=cfg.seed, index=index, background="supplied"
        )
    except _FAILURES as exc:
        return {**row, "status": "injection_failed", "error": type(exc).__name__}
    row["trial_sha256"] = _fingerprint(curve)
    control = truth["family"] == "control"
    if control:
        valid = base.valid & np.isfinite(base.direct_flux)
        if np.allclose(
            curve.direct_flux[valid], base.direct_flux[valid], rtol=1e-14, atol=0
        ):
            return {**row, "status": "unchanged"}
    else:
        if truth["family"] == "lens":
            truth["short"] = truth["t_e_days"] < searches[1].short_event_days
        row.update(truth=truth, window=_geometry(curve, truth, searches))
    trial = _search(curve, searches, cancel)
    row["search"] = trial
    if trial["errors"]:
        return {**row, "status": "search_failed"}
    row["status"] = "ok"
    row["prior_alert"] = bool(original["signals"])
    if not control:
        row.update(_score(truth, row["window"], original, trial))
    return row


def _rate95(rows, predicate):
    # One draw per source within each scenario, never pooled across scenarios.
    return _rate(rows, predicate, True)


def _counts(rows, name):
    return dict(Counter(r[name] for r in rows))


def _scenario(rows):
    paired = [r for r in rows if r["status"] == "ok"]
    testable = [r for r in paired if r["testable"]]
    quiet = [r for r in testable if not r["prior_alert"]]
    injected = [r for r in rows if "window" in r]

    def recovered(r):
        return r["outcome"] == "recovered"

    ranges = {}
    for name in (
        "period_days",
        "duration_hours",
        "depth",
        "t_e_days",
        "source_fraction",
        "centered_white_snr",
    ):
        values = [r["truth"][name] for r in injected if name in r["truth"]]
        if values:
            ranges[name] = {
                "min": min(values),
                "median": np.median(values),
                "max": max(values),
            }
    result = {
        "planned": len(rows),
        "status": _counts(rows, "status"),
        "injections": ranges,
        "windows": _counts((r["window"] for r in injected), "reason"),
        "covered": _rate95(injected, lambda r: r["window"]["covered"]),
        "paired_outcomes": _counts(paired, "outcome"),
        "raw_matches": _counts((r["match"] for r in paired), "class"),
        "prior_alerts": sum(r["prior_alert"] for r in paired),
        "coincident_prior": sum(r["confounded"] for r in paired),
        "testable_recovery": _rate95(testable, recovered),
        "quiet_source_recovery": _rate95(quiet, recovered),
        "all_paired_success": _rate95(paired, recovered),
    }
    if any("stellar_model" in r["truth"] for r in injected):
        result["stellar_models"] = _counts(
            (r["truth"] for r in injected), "stellar_model"
        )
    if any(r["truth"]["family"] == "lens" for r in injected):
        supported = [r for r in testable if recovered(r)]
        classified = [r for r in supported if "timescale_class_match" in r["match"]]
        result["lens_characterization"] = {
            "timescale_status": dict(
                Counter(
                    r["match"].get("timescale_status", "unknown") for r in supported
                )
            ),
            "classified_timescale": _rate95(
                supported, lambda r: "timescale_class_match" in r["match"]
            ),
            "correct_among_classified": _rate95(
                classified, lambda r: r["match"]["timescale_class_match"]
            ),
            "recovered_within_20_percent": _rate95(
                testable,
                lambda r: recovered(r)
                and abs(r["match"].get("t_e_relative_error", float("inf"))) <= 0.2,
            ),
        }
    if any("anomaly" in r["truth"] for r in injected):
        anomaly = [r for r in testable if r["window"]["anomaly_covered"]]
        result["anomaly_recovery"] = _rate95(
            anomaly, lambda r: recovered(r) and r["match"].get("anomaly_match")
        )
    return result


def _control(rows):
    paired = [r["control"] for r in rows if r["control"]["status"] == "ok"]
    quiet = [r for r in paired if not r["prior_alert"]]

    def alert(r):
        return bool(r["search"]["signals"])

    return {
        "method": "within_filter_standardized_residual_block_permutation",
        "status": _counts((r["control"] for r in rows), "status"),
        "alert": _rate95(paired, alert),
        "alert_after_quiet_original": _rate95(quiet, alert),
        "transit_or_single_dip": _rate95(
            paired,
            lambda r: any(
                s["kind"] in ("transit", "single_dip") for s in r["search"]["signals"]
            ),
        ),
        "lens": _rate95(
            paired,
            lambda r: any(
                s["kind"] in ("microlensing", "short_lens")
                for s in r["search"]["signals"]
            ),
        ),
    }


def _software(saved):
    here = Path(__file__).parent
    names = [
        p
        for p in here.glob("*.py")
        if p.name.startswith(
            (
                "transit",
                "lens",
                "benchmark",
                "coverage",
                "sensitivity",
                "models",
                "files",
            )
        )
    ]
    versions = {p.name: file_sha(p) for p in names}
    prior = saved.get("source_sha256", {})
    packages = _versions()
    return {
        "python": platform.python_version(),
        "packages": packages,
        "revision_packages": {k: saved.get("modules", {}).get(k) for k in packages},
        "code_sha256": digest(versions),
        "revision_pipeline": saved.get("version"),
        "search_code_matches_revision": all(
            versions[k] == prior.get(k)
            for k in versions
            if k.startswith(("lens", "transit"))
        )
        if prior
        else None,
    }


def run_audit(
    workspace: Path,
    run_id: str,
    *,
    revision=None,
    config=None,
    cancel=None,
    progress=None,
):
    """Return portable aggregate evidence and a separate, local replay ledger."""
    cfg = config or AuditConfig()
    rev, saved, keys, software, searches = _revision(workspace, run_id, revision)
    if progress:
        progress(f"Checking {len(keys)} saved curves")
    selected, sampling = _sample(rev, keys, searches, cfg, cancel)
    records = []

    def audited():
        for number, (key, error, group) in enumerate(selected, 1):
            if progress:
                progress(f"Searching source {number} of {len(selected)}")
            source = _read(rev, key)
            # Independent photometry channels never received the injected event.
            # Use the same retained channels in every search, including originals.
            base = _altered_curve(source, source.flux.copy())
            original = _search(base, searches, cancel)
            records.append(
                {
                    "source_key": key,
                    "stratum": group,
                    "median_error_ppm": error,
                    "time_system": source.time_system,
                    "curve_file_sha256": file_sha(
                        source_path(rev, key).with_suffix(".npz")
                    ),
                    "input_sha256": _fingerprint(base),
                    "original": original,
                    "control": _trial(
                        base, key, "correlated_noise", original, searches, cfg, cancel
                    ),
                    "scenarios": {
                        s: _trial(base, key, s, original, searches, cfg, cancel)
                        for s in cfg.scenarios
                    },
                }
            )
            yield source

    metrics = sampling_summary(audited(), cancel=cancel)
    originals = [r["original"] for r in records if not r["original"]["errors"]]
    scenarios = {
        s: _scenario([r["scenarios"][s] for r in records]) for s in cfg.scenarios
    }
    control = _control(records)
    failures = (
        len(records)
        - len(originals)
        + control["status"].get("search_failed", 0)
        + control["status"].get("injection_failed", 0)
        + sum(
            x["status"].get(k, 0)
            for x in scenarios.values()
            for k in ("search_failed", "injection_failed")
        )
    )
    sampling["selected_inputs_sha256"] = digest(
        sorted((r["source_key"], r["curve_file_sha256"]) for r in records)
    )
    summary = {
        "version": 1,
        "experiment": "paired_flux_injections",
        "run": {k: saved[k] for k in ("id", "revision", "mode", "data_kind")},
        "exposures": saved["counts"]["exposures"],
        "config": cfg,
        "sampling": sampling,
        "software": _software(software),
        "search_settings": {"transit": searches[0], "lensing": searches[1]},
        "matching": {
            "period_relative_tolerance": PERIOD_TOLERANCE,
            "aliases": ALIASES,
            "minimum_transits": 3,
            "minimum_midpoints_per_transit": 3,
            "minimum_lens_wing_points_per_side": 3,
            "minimum_lens_peak_points": searches[1].min_event_points,
            "maximum_epoch_error_in_widths": 0.5,
            "lens_width_ratio": [0.25, 4],
        },
        "measurement_summary": metrics,
        "failures": failures,
        "originals": {
            "failed": len(records) - len(originals),
            "alert": _rate95(originals, lambda r: r["signals"]),
            "periodic_grid": _counts(originals, "periodic_grid"),
        },
        "negative_control": control,
        "scenarios": scenarios,
        "interpretation": {
            "covered": "At least three sampled transits, or a resolved lens peak with both wings in one band.",
            "raw_matches": "Timing and shape matches can include unresolved or pre-existing signals.",
            "testable_recovery": "Supported new matches among covered pairs in search range with no coincident prior. A periodic scan is required for transits.",
            "quiet_source_recovery": "Same test restricted to sources without any original alert.",
            "all_paired_success": "Supported new matches per successful pair, including uncovered injections in the denominator.",
        },
        "limitations": [
            "Current searches use the saved settings. Injection changes primary flux only. Independent photometry, pixel extraction, field checks and catalog review are outside this test.",
            "Events are imposed draws. Lens peaks are placed between 42% and 58% of elapsed time. Coverage and recovery describe only this roster and experiment.",
            "Originals may contain signals. Permutations preserve some real variability and destroy other correlations. Control alert rates cannot estimate survey false-alarm probability.",
            "Wilson 95% intervals are nominal summaries within each scenario. Sources may share exposures. Scenarios on one source are paired and must not be pooled.",
        ],
    }
    return json_safe({"summary": summary, "records": records})
