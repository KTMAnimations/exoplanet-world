"""Measure the catalog hypothesis on the same exposures in calibrated WFI images."""

from __future__ import annotations

import numpy as np

from . import RAMP_POLICIES
from .archive import Product
from .config import utc_string
from .files import digest, load_curve, lock, read, record, save, source_path
from .workspace import Conflict


def _subset(products, curve, signal, limit):
    """Deterministic selection uses exposure times only, never measured amplitudes."""
    if len(products) <= limit:
        return products
    times = {str(i): t for i, t in zip(curve.exposure_id, curve.time) if np.isfinite(t)}
    pool = [p for p in products if p.dataset in times]
    if not pool:
        raise ValueError("No common timed detector exposures in the catalog record.")
    t = np.array([times[p.dataset] for p in pool])
    distance = t - signal["epoch"]
    if signal.get("period_days"):
        period = signal["period_days"]
        distance -= period * np.rint(distance / period)
    width = max(signal["duration_hours"] / 48, 1e-8)
    # Reserve room on both sides. Sample across the run so one densely
    # sampled crossing cannot displace all the later events or baseline.
    event = np.flatnonzero(abs(distance) <= width)
    before = np.flatnonzero(distance < -1.5 * width)
    after = np.flatnonzero(distance > 1.5 * width)
    chosen = set()

    def take(indices, budget):
        if budget > 0 and len(indices):
            chosen.update(
                indices[
                    np.linspace(
                        0, len(indices) - 1, min(budget, len(indices)), dtype=int
                    )
                ].tolist()
            )

    take(event, limit // 2)
    take(before, limit // 4)
    take(after, limit // 4)
    take(
        np.asarray([i for i in range(len(pool)) if i not in chosen], dtype=int),
        limit - len(chosen),
    )
    return [pool[i] for i in sorted(chosen)]


def create_check(
    ws, run_id: str, rid: str, *, max_exposures=48, ramp_policy="recovered", local=None
):
    """Start an explicitly requested, owner-scoped, one-target re-extraction."""
    from .review import extra, save_extra

    if type(max_exposures) is not int or not 1 <= max_exposures <= (
        100 if ws.hosted else 1000
    ):
        raise ValueError("Choose 1 to 100 exposures online or up to 1,000 locally.")
    if ramp_policy not in RAMP_POLICIES:
        raise ValueError("Unknown WFI image ramp policy.")
    path = ws.path(run_id)
    cfg = read(path / "config.json")
    if cfg.get("product") != "catalog" or cfg["mode"] not in {
        "commissioning",
        "archive",
    }:
        raise ValueError("Select an observational WFI catalog signal.")
    rev, data, row = record(path, rid)
    signal = row.get("signal")
    if not signal or data["source"].get("ra_deg") is None:
        raise ValueError(
            "The image check requires a measured signal with a sky position."
        )
    manifest = read(rev / "manifest.json")
    products = [Product.from_dict(p) for p in manifest["products"]]
    if not products or any(p.kind != "catalog" for p in products):
        raise ValueError("An exposure-level WFI catalog selection is required.")
    curve = load_curve(source_path(rev, rid[6:22]).with_suffix(".npz"))
    if curve.exposure_id is None:
        raise ValueError("The photometry must carry detector exposure IDs.")
    selected = _subset(products, curve, signal, max_exposures)
    options = local or {}
    if set(options) - {"psf", "cache", "manifest", "offline"}:
        raise ValueError("Unexpected image-check options.")
    pair = {
        "run_id": run_id,
        "result_id": rid,
        "source": data["source"],
        "requested_at": utc_string(),
        "catalog_exposures": len(products),
        "selection": [p.dataset for p in selected],
        "signal_sha256": digest(signal),
        "ramp_policy": ramp_policy,
    }
    request = {
        **{
            k: cfg[k]
            for k in (
                "program",
                "detector",
                "band",
                "min_period_days",
                "max_period_days",
                "min_snr",
                "search",
            )
        },
        "mode": "archive",
        "name": ("Images · " + signal["source_id"])[:80],
        "product": "image",
        "max_exposures": len(selected),
        "max_sources": 1,
        "ramp_policy": ramp_policy,
    }
    if not options.get("manifest"):
        request["visits"] = sorted({p.visit_id for p in selected})
        if len(selected) <= 200:
            request["datasets"] = [p.dataset for p in selected]
    with lock(rev / f".image-check-{rid}"):
        prior = extra(rev, rid).get("image_check")
        if prior:
            state = ws.get(prior["run_id"])
            if state["state"] in {"queued", "running", "paused"}:
                if prior.get("ramp_policy") == ramp_policy and prior.get(
                    "selected"
                ) == len(selected):
                    return state
                raise Conflict(
                    "Finish or cancel the existing image check before changing the exposure selection."
                )
        run = ws.create(request, local=local, _pair=pair)
        save_extra(
            path,
            rid,
            {
                "image_check": {
                    "run_id": run["id"],
                    "selected": len(selected),
                    "ramp_policy": ramp_policy,
                    "requested_at": pair["requested_at"],
                }
            },
        )
        return run


def restrict(items, audit, pair):
    """Intersect with original detector IDs after archive revision selection."""
    requested = set(pair["selection"])
    rows = [p for p in items if p.dataset in requested and p.kind == "image"]
    missing = sorted(requested - {p.dataset for p in rows})
    audit.update(
        unfiltered_products=len(items),
        returned_products=len(rows),
        bytes=sum(p.size for p in rows),
        original_catalog_exposures=pair["catalog_exposures"],
        requested_image_exposures=len(requested),
        missing_paired_exposures=missing,
    )
    return rows


def finish_check(job, rows, pair):
    """Save the fixed-window comparison even if the blind image search is quiet."""
    from .paired_photometry import compare_photometry
    from .review import _localize, extra, save_extra

    job.check()
    target = pair["result_id"]
    source_pathname = job.workspace.path(pair["run_id"])
    original, _, parent = record(source_pathname, target)
    signal = parent["signal"]
    if digest(signal) != pair["signal_sha256"]:
        raise ValueError("The original signal has changed. Start a new image check.")
    candidates = [r for r in rows if r["source_id"] == signal["source_id"]]
    if not candidates:
        raise ValueError("The requested source is missing from the WFI image results.")
    row = next((r for r in candidates if r["kind"] == signal["kind"]), candidates[0])
    rid = row["id"]
    catalog = load_curve(source_path(original, target[6:22]).with_suffix(".npz"))
    images = load_curve(source_path(job.rev, rid[6:22]).with_suffix(".npz"))
    comparison = compare_photometry(catalog, images, signal)
    key = job.state["id"]
    comparison.update(
        catalog_run=pair["run_id"],
        catalog_result=target,
        image_run=key,
        image_result=rid,
        signal_sha256=pair["signal_sha256"],
        requested_count=len(pair["selection"]),
        original_count=pair["catalog_exposures"],
        ramp_policy=pair["ramp_policy"],
        original_selection=read(original / "manifest.json")["fingerprint"],
        image_selection=job.manifest["fingerprint"],
    )
    # A separate detection on the images can have a different epoch. Never
    # overwrite that signal's independently localized stamp or review.
    if job.measurements and comparison["status"] != "incompatible":
        try:
            comparison["fixed_localization"] = _localize(
                job, rid, signal, save_stamp=row["kind"] in {"no_signal", "failed"}
            )
        except (ValueError, ArithmeticError, RuntimeError):
            comparison["fixed_localization"] = {
                "status": "unresolved",
                "reason": "The original event could not be located on the images.",
            }
    save(job.rev / "paired.json", comparison)
    for item in candidates:
        values = {"paired_photometry": comparison}
        if item["kind"] in {"no_signal", "failed"} and comparison.get(
            "fixed_localization"
        ):
            # Pixels saved for a quiet image search belong to the *original*
            # hypothesis. Preserve the correct sign, label and pair selection.
            values["localization"] = comparison["fixed_localization"]
        save_extra(job.path, item["id"], values)
    with lock(original / f".image-check-{target}"):
        link = extra(original, target).get("image_check") or {}
        if link.get("run_id") == key:
            save_extra(source_pathname, target, {"paired_photometry": comparison})
    if comparison["status"] in {"incompatible", "inconclusive", "discrepant"}:
        job.warn(comparison["reason"])
