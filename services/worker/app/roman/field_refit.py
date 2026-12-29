"""Remeasure one owner's flagged WFI field using a fresh, pinned search.

Web clients confirm an exact set of IDs from a completed revision. No caller
supplies a file, product location, owner, recipe or archive metadata here.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from .files import digest, optional, read, revision_dir
from .workspace import Conflict


def create(ws, run_id, payload):
    from .combine import select_subset

    if not ws.hosted or set(payload) != {"action", "revision", "exclude", "max_bytes"}:
        raise ValueError(
            "Confirm the revision, exposure IDs and maximum product bytes."
        )
    revision, ids, limit = (payload[k] for k in ("revision", "exclude", "max_bytes"))
    if (
        payload["action"] != "refit"
        or type(revision) is not int
        or revision <= 0
        or type(limit) is not int
        or limit <= 0
        or not isinstance(ids, list)
        or not 1 <= len(ids) <= 1024
        or not all(isinstance(v, str) and len(v) == 36 for v in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Invalid exposure comparison request.")
    path = ws.path(run_id)
    parent = ws.get(run_id)
    if (
        parent["mode"] not in {"archive", "commissioning"}
        or parent.get("field_refit")
        or parent["revision"] < revision
    ):
        raise Conflict("Choose an original, completed WFI revision.")
    rev = revision_dir(path, revision)
    saved = read(rev / "completed.json")
    if (
        saved["state"] not in {"complete", "waiting"}
        or saved["counts"]["failed"]
        or saved["revision"] != revision
    ):
        raise Conflict("A completed search without failed sources is required.")
    checks = optional(rev / "coverage.json", {}).get("exposure_checks") or {}
    flagged = checks.get("flagged_ids")
    if flagged is None:  # Older runs listed at most twenty examples.
        flagged = [r["exposure_id"] for r in checks.get("examples", [])]
    if len(ids) != checks.get("flagged") or sorted(ids) != sorted(flagged):
        raise Conflict(
            "The exposure list differs from the recorded flags. Reload the search."
        )
    # Only the server's own bounded export passes through the same provenance,
    # receipt and comparison-star checks as the offline remeasurement command.
    with tempfile.TemporaryDirectory(dir=ws.root) as tmp:
        bundle = Path(tmp) / "parent.zip"
        bundle.write_bytes(ws.export(run_id, revision=revision))
        frozen, _, products, _ = select_subset(
            bundle, None, set(ids), "Check the effect of flagged field exposures."
        )
    sensitivity = frozen["audit"]["sensitivity"]
    if (
        sensitivity["baseline"]["run_id"] != run_id
        or sensitivity["baseline"]["revision"] != revision
    ):
        raise Conflict("The original search revision has changed.")
    total_bytes = sum(p.size for p in products)
    if total_bytes > limit:
        raise ValueError("The retained products exceed the requested byte limit.")
    if len(products) < 12:
        raise ValueError("Fewer than 12 exposures would remain.")
    cfg = read(path / "config.json")
    keep = {p.dataset for p in products}
    if cfg.get("datasets"):
        cfg["datasets"] = [value for value in cfg["datasets"] if value in keep]
        cfg.pop("visits", None)  # parse() derives the visits from the retained IDs.
    cfg.update(
        name=f"Exposure check · {cfg['detector']} {cfg['band']} · {len(products)} of {len(products) + len(ids)}",
        watch=False,
        catalog_checks=False,
        max_exposures=len(products),
    )
    source = {
        "run_id": run_id,
        "revision": revision,
        "excluded": len(ids),
        "retained": len(products),
        "product_bytes": total_bytes,
        "mask_sha256": sensitivity["mask_sha256"],
    }
    return ws.create(cfg, _refit=(source, frozen))


def bind(job):
    """Reattach the immutable selection on first run and every restart."""
    path = job.path / "field-selection.json"
    if not job.hosted or job.state["watch"] or job.cfg.get("catalog_checks"):
        raise ValueError("Invalid exposure check settings.")
    frozen = read(path)
    if digest([job.cfg, frozen]) != job.state.get("_refit_sha256"):
        raise ValueError("The saved exposure comparison or its settings changed.")
    recipe = frozen["replay"]
    job.local = {
        "manifest": str(path),
        **{k: recipe[k] for k in ("transit", "lensing")},
    }
    return frozen


def verify(job, frozen):
    if (
        job.manifest["sha256"] != frozen["sha256"]
        or job.manifest["fingerprint"] != frozen["fingerprint"]
        or job.provenance.get("replay_sha256") != frozen["replay"]["sha256"]
        or any(
            job.provenance["search"][k] != frozen["replay"][k]
            for k in ("transit", "lensing")
        )
    ):
        raise ValueError(
            "The exposure check differs from the pinned products or search settings."
        )
