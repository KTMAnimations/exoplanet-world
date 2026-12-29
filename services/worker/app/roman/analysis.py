"""Search a frozen light curve. No calls to remote services or shared state."""

from __future__ import annotations

import logging
import multiprocessing
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from .assessment import assess
from .files import (
    load_curve,
    optional,
    result_id,
    revision_dir,
    save,
    sorted_ledger,
    source_path,
)
from .models import LightCurve, json_safe
from .workspace import COUNTS, NON_SIGNALS

logger = logging.getLogger(__name__)


def settings(cfg: dict, local: dict):
    from .lensing import LensConfig
    from .transit import TransitConfig

    t = {
        "min_period_days": cfg["min_period_days"],
        "max_period_days": cfg["max_period_days"],
        "min_snr": cfg["min_snr"],
        "single_min_snr": max(8.0, cfg["min_snr"]),
        "preferred_band": cfg.get("band", "F146"),
        **local.get("transit", {}),
    }
    lens = {"min_snr": max(8.0, cfg["min_snr"]), **local.get("lensing", {})}
    try:
        return TransitConfig(**t), LensConfig(**lens)
    except TypeError as exc:
        raise ValueError(f"Invalid search option. {exc}") from None


def previous(rev: Path, key: str, curve: LightCurve) -> list[dict]:
    """Score today's new measurements before refitting yesterday's signals."""
    from .transit import check_predictions
    from .microlens_forecast import check_lens_prediction

    prior = optional(source_path(rev, key).with_suffix(".json"))
    outcomes = []
    for row in (prior or {}).get("results", []):
        if row["summary"]["kind"] == "transit":
            outcome = check_predictions(curve, row["signal"])
        elif row["summary"]["kind"] in {"microlensing", "short_lens"}:
            outcome = check_lens_prediction(curve, row["signal"])
        else:
            continue
        outcomes.append(
            {
                "prior_result_id": row["summary"]["id"],
                "prior_kind": row["summary"]["kind"],
                **outcome,
            }
        )
    return outcomes


def _summary(curve, signal, revision, index, errors, diagnostics):
    reason = "failed" if errors else "no_signal"
    kind = signal["kind"] if signal else reason
    item = signal or {}
    flags = list(item.get("flags", [])) + list(errors)
    if signal is None:
        flags.extend(
            x["reason"]
            for x in diagnostics.values()
            if isinstance(x, dict) and x.get("reason")
        )
    if curve.time_system != "BJD_TDB":
        flags.append(
            f"Native {curve.time_system} timestamps. Verify the observer and barycentric correction before combining data."
        )
    return {
        "id": result_id(revision, curve.source_id, index),
        "source_id": curve.source_id,
        "ra_deg": curve.source.ra_deg,
        "dec_deg": curve.source.dec_deg,
        "kind": kind,
        "time_system": curve.time_system,
        "event_count": item.get("event_count", 0),
        **{
            key: item.get(key)
            for key in ("snr", "epoch", "period_days", "duration_hours", "depth")
        },
        "flags": list(dict.fromkeys(flags)),
        "usable": int(np.count_nonzero(curve.valid)),
        "total": len(curve.time),
        "localization_status": None,
        "catalog_status": None,
        "disposition": (assess(signal) or {}).get("disposition"),
    }


def _analyze(args):
    from .lensing import search_lensing
    from .transit import search_transits

    rev, revision, key, mode, t_cfg, l_cfg = args
    base = source_path(rev, key)
    path = base.with_suffix(".json")
    record = optional(path)
    if not record or record["failed"]:
        curve = load_curve(base.with_suffix(".npz"))
        tests = (
            previous(revision_dir(rev.parent, revision - 1), key, curve)
            if revision > 1
            and optional(
                revision_dir(rev.parent, revision - 1) / "completed.json", {}
            ).get("state")
            in {"waiting", "complete"}
            else []
        )
        errors = []
        diagnostics = {}
        signals = []
        for name, search, config in [
            ("transit", search_transits, t_cfg),
            ("lensing", search_lensing, l_cfg),
        ]:
            if mode not in {"both", name}:
                continue
            try:
                res = search(curve, config=config)
                diagnostics[name] = res["diagnostics"]
                signals.extend(res["signals"])
            except (
                ArithmeticError,
                ValueError,
                RuntimeError,
                np.linalg.LinAlgError,
            ) as exc:
                logger.warning(
                    "Roman search %s failed for source %s", name, key, exc_info=True
                )
                error = f"{name} fitting failed ({type(exc).__name__}). This search is incomplete."
                errors.append(error)
                diagnostics[name] = {"error": error}
        kinds = {s["kind"] for s in signals}
        if (kinds & {"transit", "single_dip"}) and (
            kinds & {"short_lens", "microlensing"}
        ):
            errors.append(
                "Both dimming and brightening searches triggered. Check for a common variability or baseline artifact."
            )
        if tests:
            diagnostics["frozen_predictions"] = tests
        results = []
        for index, signal in enumerate(signals or [None]):
            summary = _summary(curve, signal, revision, index, errors, diagnostics)
            if signal:
                signal = {**signal, "flags": summary["flags"]}
            results.append({"summary": summary, "signal": signal})
        record = json_safe(
            {
                "diagnostics": diagnostics,
                "results": results,
                "source": curve.source,
                "metadata": curve.metadata,
                "flux_kind": curve.flux_kind,
                "failed": any(
                    "error" in diagnostics.get(k, {}) for k in ("transit", "lensing")
                ),
            }
        )
        save(path, record)
    return (
        [r["summary"] for r in record["results"]],
        record["diagnostics"].get("frozen_predictions", []),
        record["failed"],
    )


def _parallel(tasks, workers, check):
    if workers == 1:
        for task in tasks:
            check()
            yield _analyze(task)
        return
    # Bound outstanding work. On large catalogs the parent never pickles
    # whole light curves or queues the entire sky into ProcessPoolExecutor.
    waiting = deque()
    with ProcessPoolExecutor(
        max_workers=workers, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        try:
            for task in tasks:
                check()
                waiting.append(pool.submit(_analyze, task))
                if len(waiting) >= 2 * workers:
                    yield waiting.popleft().result()
            while waiting:
                check()
                yield waiting.popleft().result()
        finally:
            for future in waiting:
                future.cancel()


def counts(
    rows: list[dict],
    *,
    exposures: int,
    sources: int,
    searched: int,
    failed: int,
    reviewed: int = 0,
) -> dict:
    return {
        **COUNTS,
        "exposures": exposures,
        "sources": sources,
        "searched": searched,
        "signals": sum(row["kind"] not in NON_SIGNALS for row in rows),
        "flagged": sum(
            row["kind"] not in NON_SIGNALS and bool(row["flags"]) for row in rows
        ),
        "reviewed": reviewed,
        "failed": failed,
    }


def search(job, keys, exposures, configs):
    revision = job.state["revision"]
    tasks = ((job.rev, revision, key, job.cfg["search"], *configs) for key in keys)
    results = []
    failures = 0
    predictions = []
    n = len(keys)
    stride = max(1, min(1000, n // 50))
    for i, (rows, tests, failed) in enumerate(
        _parallel(tasks, job.local.get("workers", 1), job.check), start=1
    ):
        failures += int(failed)
        results.extend(rows)
        predictions.extend(tests)
        if i == n or i == 1 or i % stride == 0:
            job.check_space()
            if n <= 10000 or i == n:
                save(job.rev / "index.json", sorted_ledger(results))
            job.progress(
                "search",
                f"Searched {i:,} of {n:,} sources.",
                50 + int(40 * i / n),
                counts=counts(
                    results, exposures=exposures, sources=n, searched=i, failed=failures
                ),
            )
    if failures:
        job.warn(
            f"{failures} sources had a search failure. Inspect the diagnostic records before interpreting the results."
        )
    if failures == n and not any(row["kind"] not in NON_SIGNALS for row in results):
        raise ValueError(
            "Every source had a failed search. Inspect the diagnostic records."
        )
    if any(row["kind"] not in NON_SIGNALS for row in results):
        from .field_vetting import vet_field
        from .files import record

        job.progress("vetting", "Checking comparison stars and coincident signals.", 90)
        checks = vet_field(job.rev, results, cancel=job.check)
        for row in results:
            rid = row["id"]
            if rid not in checks:
                continue
            report = checks[rid]
            save(job.rev / "field" / (rid + ".json"), report)
            _, _, item = record(job.path, rid)
            row["disposition"] = assess(item["signal"], {"field_vetting": report})[
                "disposition"
            ]
            row["flags"] = list(
                dict.fromkeys([*row["flags"], *report.get("flags", [])])
            )
        # One atomic replacement to publish field-level evidence. The individual
        # blind-search records stay unmodified for later prediction checks.
        save(job.rev / "field.json", checks)
        save(job.rev / "index.json", sorted_ledger(results))
        job.update(
            counts=counts(
                results, exposures=exposures, sources=n, searched=n, failed=failures
            )
        )
    if predictions:
        save(job.rev / "predictions.json", predictions)
        from .review import save_extra

        for item in predictions:
            save_extra(
                job.path,
                item["prior_result_id"],
                {"follow_up": {**item, "new_revision": revision}},
            )
    return sorted_ledger(results)
