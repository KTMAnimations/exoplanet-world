"""Offline injection and recovery through both production Roman searches."""

from __future__ import annotations

import csv
import hashlib
import importlib.metadata
import os
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from .benchmark_metrics import ALIASES, PERIOD_TOLERANCE, coverage, match, summarize
from .benchmark_signals import (
    SCENARIOS,
    STRESS_SCENARIOS,
    SUPPORTED_SCENARIOS,
    inject,
    synthetic_background,
)
from .models import LightCurve, json_safe

__all__ = [
    "BenchmarkConfig",
    "SCENARIOS",
    "STRESS_SCENARIOS",
    "demo_curve",
    "demo_curves",
    "replay_case",
    "run_benchmark",
]


@dataclass(frozen=True)
class BenchmarkConfig:
    seed: int = 1420
    trials: int = 12
    days: float = 14.0
    include_pixels: bool = False
    scenarios: tuple[str, ...] = SCENARIOS

    def __post_init__(self):
        if type(self.seed) is not int or self.seed < 0:
            raise ValueError("Benchmark seed must be a nonnegative integer.")
        if type(self.trials) is not int or self.trials < 1:
            raise ValueError("Benchmark trials must be a positive integer.")
        if type(self.days) not in (int, float) or not 0.25 <= self.days <= 365.25:
            raise ValueError("Synthetic span must be between 0.25 and 365.25 days.")
        if type(self.include_pixels) is not bool:
            raise ValueError("include_pixels must be a Boolean.")
        if (
            not isinstance(self.scenarios, (list, tuple))
            or not self.scenarios
            or any(s not in SUPPORTED_SCENARIOS for s in self.scenarios)
        ):
            raise ValueError(
                "Provide a nonempty sequence of recognized benchmark scenarios."
            )
        object.__setattr__(self, "scenarios", tuple(self.scenarios))


def demo_curve(
    kind: str = "transit", *, seed: int = 1420, days: float = 14.0
) -> LightCurve:
    """Build a labeled synthetic example in memory without touching the archive."""
    BenchmarkConfig(seed=seed, days=days, scenarios=(kind,))
    index = SUPPORTED_SCENARIOS.index(kind)
    base = synthetic_background(kind, seed=seed, index=index, days=days)
    curve, _ = inject(base, kind, seed=seed, index=index, background="synthetic")
    return curve


def demo_curves(*, seed: int = 1420, days: float = 14.0) -> list[LightCurve]:
    return [
        demo_curve(kind, seed=seed, days=days) for kind in ("transit", "microlensing")
    ]


def _fingerprint(curve):
    """Digest search inputs without copying private headers into a report."""
    digest = hashlib.sha256()
    digest.update(f"{curve.time_system}/{curve.flux_kind}".encode())
    for array in (
        curve.time,
        curve.flux,
        curve.error,
        curve.exposure_s,
        curve.band,
        curve.quality,
        curve.reference_flux,
    ):
        if array is not None:
            digest.update(f"{array.dtype}/{array.shape}".encode())
            digest.update(array.tobytes())
    return digest.hexdigest()


def replay_case(
    report: dict, index: int, *, background: LightCurve | None = None
) -> LightCurve:
    """Regenerate one benchmark input, checking both arrays against the record."""
    if (
        report.get("version") != 1
        or type(index) is not int
        or not 0 <= index < len(report["cases"])
    ):
        raise ValueError("Unsupported benchmark report or case index.")
    case = report["cases"][index]
    if case["status"] != "ok" or case["index"] != index:
        raise ValueError("Replay requires a completed trial at the given index.")
    config = BenchmarkConfig(**report["config"])
    scenario = config.scenarios[index % len(config.scenarios)]
    if scenario != case["scenario"]:
        raise ValueError("Trial scenario disagrees with the saved configuration.")
    if case["background"] == "synthetic":
        if background is not None:
            raise ValueError("A synthetic trial generates its own background.")
        background = synthetic_background(
            scenario, seed=config.seed, index=index, days=config.days
        )
    if (
        background is None
        or background.source_id != case["source_id"]
        or _fingerprint(background) != case["background_sha256"]
    ):
        raise ValueError(
            "Supply the original light curve. The background does not match."
        )
    curve, _ = inject(
        background,
        scenario,
        seed=config.seed,
        index=index,
        background=case["background"],
    )
    if _fingerprint(curve) != case["trial_sha256"]:
        raise ValueError(
            "Replayed measurements differ. Check the input, code revision and library versions."
        )
    return replace(
        curve.subset(slice(None)),
        metadata={
            **curve.metadata,
            "data_kind": "synthetic",
            "synthetic": True,
            "benchmark_index": index,
        },
    )


def _compact_signal(signal):
    keys = (
        "kind",
        "stage",
        "band",
        "primary_band",
        "epoch",
        "epoch_err_days",
        "period_days",
        "period_err_days",
        "duration_hours",
        "depth",
        "depth_err",
        "snr",
        "event_count",
        "t_e_days",
        "u0",
        "flags",
        "time_system",
    )
    result = {k: signal[k] for k in keys if k in signal}
    vetting = signal.get("vetting") or {}
    if vetting.get("status"):
        result["vetting_status"] = vetting["status"]
    if vetting.get("timescale_status"):
        result["timescale_status"] = vetting["timescale_status"]
        geometry = vetting.get("geometry_test") or {}
        for key in (
            "factor_three_degenerate",
            "factor_three_delta_chi2",
            "local_baseline_points",
        ):
            if key in geometry:
                result[key] = geometry[key]
    if "anomalies" in signal:
        result["anomalies"] = [
            {
                k: a[k]
                for k in ("epoch", "duration_hours", "snr", "sign", "band")
                if k in a
            }
            for a in signal["anomalies"]
        ]
    return result


def _search(curve, searches, cancel):
    signals, diagnostics, elapsed = [], {}, 0.0
    for name, search, config in searches:
        if cancel:
            cancel()
        started = time.perf_counter()
        result = search(curve, config=config)
        elapsed += time.perf_counter() - started
        for s in result["signals"]:
            if s.get("time_system", curve.time_system) != curve.time_system:
                raise ValueError(
                    f"{name} search returned an epoch in a different time system."
                )
            signals.append(_compact_signal(s))
        audit = result["diagnostics"]
        diagnostics[name] = {
            "signal_count": len(result["signals"]),
            **{key: audit[key] for key in ("status", "reason") if key in audit},
        }
    return {"signals": signals, "diagnostics": diagnostics, "search_seconds": elapsed}


def _versions():
    result = {}
    for name in ("numpy", "scipy", "astropy", "batman-package", "VBMicrolensing"):
        try:
            result[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            result[name] = None
    return result


def _csv_text(value):
    # User-supplied identifiers and unavailable reasons can be spreadsheet formulas.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _csv_row(case):
    truth = case.get("truth", {})
    audit = case.get("coverage", {})
    result = case.get("match", {})
    signals = case.get("signals", [])
    best = signals[result["signal_index"]] if "signal_index" in result else {}
    return {
        "index": case["index"],
        "source_id": _csv_text(case["source_id"]),
        "background": case["background"],
        "background_index": case.get("background_index"),
        "background_sha256": case["background_sha256"],
        "trial_sha256": case.get("trial_sha256"),
        "scenario": case["scenario"],
        "status": case["status"],
        "reason": _csv_text(case.get("reason")),
        "time_system": case["time_system"],
        "observations": audit.get("observations"),
        "valid": audit.get("valid"),
        "covered": audit.get("covered"),
        "events": audit.get("event_count"),
        "true_epoch": truth.get("epoch"),
        "true_period_days": truth.get("period_days"),
        "true_duration_hours": truth.get("duration_hours"),
        "true_depth": truth.get("depth"),
        "true_t_e_days": truth.get("t_e_days"),
        "true_anomaly_epoch": truth.get("anomaly", {}).get("epoch"),
        "true_anomaly_sign": truth.get("anomaly", {}).get("sign"),
        "ideal_white_snr": truth.get("ideal_white_snr"),
        "centered_white_snr": truth.get("centered_white_snr"),
        "match": result.get("class"),
        "confounded": case.get("confounded"),
        "anomaly_match": result.get("anomaly_match"),
        "signal_count": len(signals) if case["status"] == "ok" else None,
        "found_kind": best.get("kind"),
        "vetting_status": best.get("vetting_status"),
        "timescale_status": best.get("timescale_status"),
        "factor_three_delta_chi2": best.get("factor_three_delta_chi2"),
        "found_epoch": best.get("epoch"),
        "found_period_days": best.get("period_days"),
        "found_depth": best.get("depth"),
        "found_t_e_days": best.get("t_e_days"),
        "found_snr": best.get("snr"),
        "search_seconds": case.get("search_seconds"),
    }


def _write_csv(path, cases):
    path = Path(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w", newline="", encoding="utf-8", dir=path.parent, delete=False
    )
    temp = Path(handle.name)
    try:
        with handle:
            writer = csv.DictWriter(handle, fieldnames=list(_csv_row(cases[0])))
            writer.writeheader()
            writer.writerows(map(_csv_row, cases))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def run_benchmark(
    curves: Sequence[LightCurve] = (),
    *,
    config: BenchmarkConfig | None = None,
    transit_config=None,
    lens_config=None,
    cancel: Callable[[], None] | None = None,
    progress: Callable[[str], None] | None = None,
    csv_path: Path | None = None,
) -> dict:
    """Run an offline challenge set. Never file, promote, or persist a candidate.

    A supplied background is also searched *before* injection. A coincident
    signal is marked confounded and cannot earn a strict recovery. Timing runs
    of both searches are recorded separately from those reference evaluations.
    """
    from .lensing import LensConfig, search_lensing
    from .transit import TransitConfig, search_transits

    started = time.perf_counter()
    config = config or BenchmarkConfig()
    transit_config = transit_config or TransitConfig()
    lens_config = lens_config or LensConfig()
    searches = (
        ("transit", search_transits, transit_config),
        ("lens", search_lensing, lens_config),
    )
    supplied = tuple(curves)
    background = "supplied" if supplied else "synthetic"
    references = {}
    cases = []
    # Draw every supplied curve once before reusing any. A separate RNG keeps
    # the injected parameters independent of target ordering or sample size.
    cycle = len(config.scenarios)
    draw = np.random.default_rng([config.seed, 0, 3])
    for i in range(config.trials):
        if cancel:
            cancel()
        scenario = config.scenarios[i % cycle]
        if progress:
            progress(f"Benchmark trial {i + 1} of {config.trials} ({scenario})")
        if supplied:
            slot = i % len(supplied)
            if slot == 0:
                order = draw.permutation(len(supplied))
            j = int(order[slot])
            base = supplied[j]
        else:
            base = synthetic_background(
                scenario, seed=config.seed, index=i, days=config.days
            )
        case = {
            "index": i,
            "scenario": scenario,
            "background": background,
            "source_id": base.source_id,
            "background_sha256": _fingerprint(base),
            "time_system": base.time_system,
        }
        cases.append(case)
        if supplied:
            case["background_index"] = j
        try:
            curve, truth = inject(
                base, scenario, seed=config.seed, index=i, background=background
            )
        except (ValueError, ImportError) as exc:
            case.update(
                status="unavailable",
                reason=str(exc),
                coverage=coverage(base, {"family": "control"}),
            )
            continue
        window = coverage(curve, truth, transit_config.preferred_band)
        case.update(
            status="ok",
            truth=truth,
            coverage=window,
            confounded=False,
            trial_sha256=_fingerprint(curve),
        )
        if truth["family"] == "lens":
            truth["short"] = truth["t_e_days"] < lens_config.short_event_days
        if supplied and truth["family"] in ("transit", "lens"):
            if j not in references:
                references[j] = {
                    "source_id": base.source_id,
                    "background_sha256": case["background_sha256"],
                    **_search(base, searches, cancel),
                }
            prior = match(truth, window, references[j]["signals"])
            case["baseline_match"] = prior
            case["confounded"] = prior["class"] in ("strict", "few_events", "alias")
        case.update(_search(curve, searches, cancel))
        case["match"] = match(truth, window, case["signals"])
    pixel_tests = []
    if config.include_pixels:
        from .benchmark_pixels import pixel_challenges

        pixel_tests = pixel_challenges(
            seed=config.seed, cancel=cancel, progress=progress
        )
    if cancel:
        cancel()
    summary = summarize(cases, not supplied)
    if pixel_tests:
        n = len(pixel_tests)
        passed = sum(bool(r["localization_matches"]) for r in pixel_tests)
        summary["pixel_localizations"] = {
            "count": passed,
            "total": n,
            "rate": passed / n,
            "ci95": None,
        }
    summary["backgrounds_available"] = len(supplied) if supplied else config.trials
    summary["backgrounds_sampled"] = len(
        {r.get("background_index", r["index"]) for r in cases}
    )
    summary["baseline_search_seconds"] = sum(
        r["search_seconds"] for r in references.values()
    )
    summary["elapsed_seconds"] = time.perf_counter() - started
    limitations = [
        "A challenge set with imposed event frequencies. Rates do not estimate survey yield or planet probability.",
        "Geometric coverage is measured before signal selection. Missing inputs are excluded and counted separately.",
        "Flux injections retain the measured errors and noise. Alternate photometry without the injection is excluded.",
        "A recovered lens window can have unresolved variability. Check supported lens recoveries before interpreting timescales.",
        "The two static binary tracks test anomaly retrieval only. No mass-ratio completeness is inferred.",
    ]
    if supplied:
        limitations.append(
            "Supplied curves can contain real signals or repeat across trials. Control alerts are not false-alarm "
            "estimates and no independent-trial confidence limits are reported."
        )
    else:
        limitations.append(
            "Cadence, instrumental errors and stellar variability are approximations. Wilson 95% intervals are "
            "nominal binomial summaries, particularly approximate for mixtures of scenarios."
        )
    if summary["unavailable"]:
        limitations.append(
            f"{summary['unavailable']} planned trials could not run. See each unavailable case for its reason."
        )
    report = json_safe(
        {
            "version": 1,
            "data_kind": "synthetic"
            if not supplied
            else "injection_on_supplied_backgrounds",
            "config": config,
            "search_configs": {"transit": transit_config, "lens": lens_config},
            "versions": _versions(),
            "matching": {
                "period_relative_tolerance": PERIOD_TOLERANCE,
                "aliases": ALIASES,
                "min_transit_events": 3,
                "max_epoch_error_in_widths": 0.5,
            },
            "summary": summary,
            "cases": cases,
            "baseline_searches": list(references.values()),
            "pixel_tests": pixel_tests,
            "limitations": limitations,
        }
    )
    if csv_path is not None:
        _write_csv(csv_path, report["cases"])
    return report
