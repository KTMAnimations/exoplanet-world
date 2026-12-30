"""Freeze MAST selection and byte identities before turning measurements into curves."""

from __future__ import annotations

import csv
import re
from pathlib import Path

from . import archive
from .config import DATA, VERSION, utc_string, utc_time
from .files import digest, file_sha, optional, read, save
from .models import Source


def commissioning_visits():
    with (DATA / "rehearsal_visits.csv").open(newline="") as stream:
        return [row["visit_id_as_text"] for row in csv.DictReader(stream)]


def _frozen(cfg, location):
    blob = read(Path(location))
    products = blob.get("products") if isinstance(blob, dict) else blob
    if not isinstance(products, list) or not products:
        raise ValueError("This manifest contains no WFI products.")
    selected = [archive.Product.from_dict(row) for row in products]
    if len({p.dataset for p in selected}) != len(selected):
        raise ValueError("The manifest repeats an exposure. Select a single revision.")
    commissioning = (
        set(commissioning_visits()) if cfg["mode"] == "commissioning" else None
    )
    for p in selected:
        if commissioning and p.visit_id not in commissioning:
            raise ValueError(
                "This visit is outside commissioning field 3. Use archive mode for other fields."
            )
        if (p.program, p.detector, p.band, p.kind) != (
            cfg["program"],
            cfg["detector"],
            cfg["band"],
            cfg["product"],
        ):
            raise ValueError(
                "Manifest products do not share the requested program, detector, filter and data level."
            )
    audit = (blob.get("audit") or {}).copy() if isinstance(blob, dict) else {}
    hashes = blob.get("sha256", {}) if isinstance(blob, dict) else {}
    if not isinstance(hashes, dict):
        raise ValueError("Invalid archive hash list.")
    if len(selected) > cfg["max_exposures"]:
        audit["truncated"] = True
    return (
        sorted(selected, key=lambda p: (p.start_utc, p.dataset))[
            : cfg["max_exposures"]
        ],
        audit,
        hashes,
    )


def discover_products(
    cfg: dict, *, rolling: bool = False, cancel=None, progress=None
) -> tuple[list[archive.Product], dict]:
    visits = cfg["visits"]
    target = (cfg["ra_deg"], cfg["dec_deg"]) if "ra_deg" in cfg else None
    if cfg["mode"] == "commissioning":
        visits = commissioning_visits()
    start, end = cfg.get("start_utc"), cfg.get("end_utc")
    if rolling:
        # Advance on *released observations*, not the computer clock. During
        # long release delays the latest usable sample can be weeks old.
        end = max(end, utc_string())
    audit = {}
    products = archive.discover(
        cfg["program"],
        detector=cfg["detector"],
        band=cfg["band"],
        visits=visits,
        **({"datasets": cfg["datasets"]} if "datasets" in cfg else {}),
        start_utc=start,
        end_utc=end,
        limit=cfg["max_exposures"],
        newest=rolling,
        kind=cfg["product"],
        target=target,
        cancel=cancel,
        progress=progress,
        audit=audit,
    )
    if rolling and products:
        window = utc_time(cfg["end_utc"]) - utc_time(start)
        cutoff = utc_time(products[-1].start_utc) - window
        products = [p for p in products if utc_time(p.start_utc) > cutoff]
        audit.update(
            rolling_after_utc=utc_string(cutoff),
            queried_products=audit.get("returned_products"),
            queried_bytes=audit.get("bytes"),
            returned_products=len(products),
            bytes=sum(p.size for p in products),
            rolling_window_products=len(products),
        )
    return products, audit


def manifest(job) -> dict:
    cfg, opts = job.cfg, job.local
    mode = cfg["mode"]
    if opts.get("images"):
        rows = []
        for idx, filename in enumerate(opts["images"]):
            job.progress(
                "inputs",
                f"Verifying local image {idx + 1} of {len(opts['images'])}.",
                3,
            )
            path = Path(filename)
            rows.append(
                {
                    "name": path.name,
                    "size": path.stat().st_size,
                    "sha256": file_sha(path),
                }
            )
        if len({row["sha256"] for row in rows}) != len(rows):
            raise ValueError("A local WFI exposure was supplied more than once.")
        return {"images": rows, "fingerprint": digest(rows)}
    if mode not in {"archive", "commissioning"}:
        return {"mode": mode, "fingerprint": digest(cfg)}
    job.progress(
        "archive",
        "Checking public Roman products at MAST."
        if not opts.get("manifest")
        else "Checking the saved product list.",
        1,
    )
    pair = optional(job.path / "paired-request.json")
    # Query full visit metadata before intersecting with the exact catalog
    # dataset IDs. The requested exposure cap applies to image transfers.
    selection = (
        {
            **cfg,
            "max_exposures": 100000
            if opts.get("manifest")
            else max(2000, len(pair["selection"]) * 5),
        }
        if pair
        else cfg
    )
    if opts.get("manifest"):
        items, audit, hashes = _frozen(selection, opts["manifest"])
    elif job.state.get("release_product") and "ra_deg" not in selection:
        from .release_watch import select_field

        items, audit = select_field(job, lambda text: job.progress("archive", text, 3))
        hashes = {}
    else:
        rolling = job.state["watch"] and (
            bool(job.state.get("release_product")) or (job.path / "poll.json").exists()
        )
        items, audit = discover_products(
            selection,
            rolling=rolling,
            cancel=job.check,
            progress=lambda text: job.progress("archive", text, 3),
        )
        hashes = {}
    warnings = []
    if pair:
        from .image_check import restrict

        items = restrict(items, audit, pair)
        warnings.append(
            "Catalog and image measurements use the same photons. Agreement tests the extraction only."
        )
        if audit["missing_paired_exposures"]:
            warnings.append(
                f"{len(audit['missing_paired_exposures'])} selected catalog exposures have no matching public image."
            )
        if len(pair["selection"]) < pair["catalog_exposures"]:
            warnings.append(
                "The image check samples the original signal and baseline within the selected exposure limit."
            )
    from .inventory import summarize_products

    summary = summarize_products(items, audit)
    warnings.extend(summary["warnings"])
    if mode == "commissioning":
        warnings.append(
            "Commissioning trial only. The short baseline cannot establish a repeating planetary orbit."
        )
    if cfg["product"] == "catalog":
        warnings.append(
            "Detector catalogs are not precision light curves. Inspect source association, blending and image-level photometry."
        )
    if len(items) >= 2:
        span = (
            utc_time(items[-1].start_utc) - utc_time(items[0].start_utc)
        ).total_seconds() / 86400
        if cfg["search"] != "lensing" and span < 2 * cfg["max_period_days"]:
            warnings.append(
                f"The {span:.3g}-day baseline cannot sample three events at the longest trial periods."
            )
    save(
        job.path / "poll.json",
        {
            "audit": audit,
            "inventory": summary,
            "checked_utc": utc_string(),
            "warnings": warnings,
        },
    )
    return {
        "products": [p.to_dict() for p in items],
        "audit": audit,
        "inventory": summary,
        "sha256": {
            p.filename: hashes[p.filename] for p in items if p.filename in hashes
        },
        "fingerprint": digest([p.revision for p in items]),
    }


class Products:
    """Keep raw hosted downloads only until read. Preserve SHA-256 receipts,
    immutable science products and compact per-exposure checkpoints.
    """

    def __init__(self, job):
        self.job = job
        self.cache = Path(job.local.get("cache", job.path / "downloads"))
        self.receipts = job.path / "receipts"
        self.items = [
            archive.Product.from_dict(row) for row in job.manifest.get("products", [])
        ]
        self.position = {p.revision: i for i, p in enumerate(self.items)}

    def load(self, p):
        job = self.job
        job.check_space(p.size)
        i = self.position[p.revision] + 1
        point = 5 + int(41 * (i - 1) / len(self.items))
        job.progress(
            "photometry", f"Reading {p.filename} ({i}/{len(self.items)}).", point
        )
        expected = job.manifest["sha256"].get(p.filename)
        old = optional(self.receipts / (p.revision + ".json"))
        if old:
            if expected and old["sha256"] != expected:
                raise ValueError(f"Conflicting recorded checksums for {p.filename}.")
            expected = old["sha256"]
        flat = self.cache / p.filename
        path = None
        if not job.hosted and flat.is_file():
            path = flat
        if path is not None:
            if path.stat().st_size != p.size:
                raise ValueError(f"Wrong file size for {p.filename}.")
            checksum = file_sha(path)
            receipt = {
                "size": p.size,
                "sha256": checksum,
                "revision": p.revision,
                "filename": p.filename,
                "source": "local",
            }
        else:
            path = archive.download(
                p,
                self.cache,
                cancel=job.check,
                offline=job.local.get("offline", False),
                expected_sha256=expected,
                progress=lambda message: job.progress("photometry", message, point),
            )
            receipt = archive.download_receipt(path)
            receipt.pop("product", None)
        if expected and receipt["sha256"] != expected:
            self.release(p, path)
            raise ValueError(
                f"Bytes differ from the recorded revision for {p.filename}. Start a new run to inspect the change."
            )
        save(self.receipts / (p.revision + ".json"), receipt)
        return path

    def release(self, p, path):
        if (
            self.job.hosted
            and path.parent.parent == self.cache / p.revision
            and path.name == p.filename
        ):
            path.unlink(missing_ok=True)

    def finish(self):
        job = self.job
        receipts = [read(self.receipts / (p.revision + ".json")) for p in self.items]
        # Recovery may have loaded a durable measurement checkpoint without
        # reopening an interrupted process's raw hosted transfer. Reconcile
        # only this run's exact, receipted products after extraction succeeds.
        if job.hosted:
            for product, receipt in zip(self.items, receipts):
                sha = receipt.get("sha256", "")
                if (
                    receipt.get("revision") == product.revision
                    and receipt.get("filename") == product.filename
                    and re.fullmatch("[0-9a-f]{64}", sha)
                ):
                    self.release(
                        product, self.cache / product.revision / sha / product.filename
                    )
        job.manifest["sha256"] = {r["filename"]: r["sha256"] for r in receipts}
        job.provenance["receipts"] = receipts
        save(job.rev / "manifest.json", job.manifest)


def _replay(job) -> dict:
    location = job.local.get("manifest")
    if not location or job.local.get("sources") or (job.path / "sources.csv").exists():
        return {}
    blob = read(Path(location))
    if not isinstance(blob, dict) or "replay" not in blob:
        return {}
    entry = blob["replay"]
    if not isinstance(entry, dict) or digest(
        {k: v for k, v in entry.items() if k != "sha256"}
    ) != entry.get("sha256"):
        raise ValueError(
            "The extraction settings in the saved manifest failed checksum verification."
        )
    if entry.get("max_sources") != job.cfg["max_sources"]:
        job.warn(
            "The source limit differs from the export. Selecting a new roster and comparison stars."
        )
        return {}
    roster = entry.get("roster")
    if not isinstance(roster, list) or not 1 <= len(roster) <= job.cfg["max_sources"]:
        raise ValueError("The replay manifest has an invalid source list.")
    psf = job.local.get("psf")
    if entry.get("psf_sha256") != (file_sha(Path(psf)) if psf else None):
        raise ValueError(
            "The original PSF library and matching checksum are required for this replay."
        )
    job.provenance["replay_sha256"] = entry["sha256"]
    return entry


def _saved_sources(rows):
    try:
        sources = [Source(**s) for s in rows]
    except (KeyError, AttributeError, TypeError, ValueError) as exc:
        raise ValueError(
            "Invalid coordinates or source metadata in the saved roster."
        ) from exc
    if any(s.ra_deg is None for s in sources) or len(
        {s.source_id for s in sources}
    ) != len(sources):
        raise ValueError(
            "The saved roster must contain unique sources with coordinates."
        )
    return sources


def _roster(job, replay) -> list[Source]:
    from .ingest import read_sources

    previous = optional(job.path / "roster.json")
    if previous:
        creation = optional(job.path / "roster-input.json", {})
        expected = creation.get("sha256")
        if expected:
            if job.provenance.get("sources_input_sha256", expected) != expected:
                raise ValueError(
                    "The source list changed. Use a new search for a different roster."
                )
            job.provenance["roster_sha256"] = expected
        return _saved_sources(previous)
    if replay:
        sources = _saved_sources(replay["roster"])
        if replay.get("comparisons") is not None:
            comparisons = _saved_sources(replay["comparisons"])
            save(job.path / "comparisons.json", comparisons)
        save(job.path / "roster.json", sources)
        return sources
    limit = job.cfg["max_sources"]
    roster = Path(job.local.get("sources", job.path / "sources.csv"))
    if roster.exists():
        sources = read_sources(roster, limit=limit, csv_only=job.hosted)
    elif job.cfg["mode"] == "commissioning":
        roster = DATA / "rehearsal_sources.csv"
        sources = read_sources(roster, limit=1000)
        # The catalog is ordered by magnitude. Cover it with a stratified
        # sample instead of returning only the brightest, saturated sources.
        limit = min(limit, len(sources))
        sources = [sources[int((i + 0.5) * len(sources) / limit)] for i in range(limit)]
    else:
        return []
    job.provenance["roster_sha256"] = file_sha(roster)
    save(job.path / "roster-input.json", {"sha256": job.provenance["roster_sha256"]})
    save(job.path / "roster.json", sources)
    return sources


def _images(job, products, sources):
    from .photometry import (
        build_curves,
        detect_sources,
        extract_frame,
        select_comparisons,
    )
    from .photometry_cache import load_frame_photometry
    from .wfi import read_frame

    psf = Path(job.local["psf"]) if job.local.get("psf") else None
    psf_hash = file_sha(psf) if psf else None
    summaries = []
    policy = job.cfg.get("ramp_policy", "strict")
    refs = optional(job.path / "comparisons.json")
    comparisons = [Source(**s) for s in (refs or [])]

    def measurement_path():
        return (
            job.path
            / "measurements"
            / (
                digest(
                    [
                        identity,
                        VERSION,
                        job.provenance.get("image_algorithm"),
                        psf_hash,
                        policy,
                        sources,
                        comparisons,
                    ]
                )
                + ".npz"
            )
        )

    items = products.items or job.manifest["images"]
    ids = set()
    for i, p in enumerate(items):
        job.check_space(32 * 1024**2)
        job.progress(
            "photometry",
            f"Measuring image {i + 1} of {len(items)}.",
            5 + int(41 * i / len(items)),
        )
        local = isinstance(p, dict)
        identity = p["sha256"] if local else p.revision
        target = measurement_path()
        if sources and target.is_file():
            measurement = load_frame_photometry(target, keep_stamps=False)
        else:
            path = Path(job.local["images"][i]) if local else products.load(p)
            try:
                if local and file_sha(path) != identity:
                    raise ValueError(
                        "The local image contents changed after selection."
                    )
                with read_frame(
                    path,
                    allow_recovered_jumps=policy in {"recovered", "uniform"},
                    allow_partial_ramps=policy == "partial",
                    use_uniform_ramps=policy == "uniform",
                ) as frame:
                    if not local:
                        frame.validate_product(p)
                    if not sources:
                        sources = detect_sources(frame, limit=job.cfg["max_sources"])
                        if not sources:
                            raise ValueError(
                                "No usable reference stars were detected in the first exposure."
                            )
                        save(job.path / "roster.json", sources)
                    if len(sources) < 30 and refs is None:
                        comparisons = select_comparisons(frame, sources, limit=32)
                        refs = comparisons
                        save(job.path / "comparisons.json", comparisons)
                    target = measurement_path()
                    exposure_id = (
                        p.dataset
                        if not local
                        else frame.provenance.get("filename") or identity
                    )
                    measurement = extract_frame(
                        frame,
                        [*sources, *comparisons],
                        exposure_id=exposure_id,
                        save_to=target,
                        psf=psf,
                    )
                del frame
            finally:
                if not local:
                    products.release(p, path)
        if measurement.exposure_id in ids:
            raise ValueError("Repeated WFI exposure identity in local images.")
        ids.add(measurement.exposure_id)
        job.measurements.append(target)
        summaries.append(measurement.summary())
        for warning in measurement.provenance.get("input", {}).get("warnings", []):
            job.warn(warning)
        del measurement
    job.provenance["frames"] = summaries
    job.provenance["comparisons"] = comparisons
    job.provenance["psf_sha256"] = psf_hash
    if products.items:
        products.finish()
    job.progress(
        "photometry", "Combining image measurements and fitting common trends.", 47
    )
    return build_curves(job.measurements, sources)


def curves(job):
    from .ingest import catalog_curves, iter_curves

    cfg, opts = job.cfg, job.local
    audit = job.provenance.setdefault("ingestion", {})
    if cfg["mode"] == "demo":
        from .benchmark import demo_curves

        return demo_curves(seed=cfg["seed"])
    if cfg["mode"] in {"upload", "benchmark"}:
        file = Path(opts.get("curves", job.path / "curves.csv"))
        if cfg["mode"] == "benchmark" and not file.exists():
            return []
        return iter_curves(
            file,
            mapping=opts.get("mapping"),
            defaults=opts.get("defaults"),
            max_sources=cfg["max_sources"],
            max_rows=250000 if job.hosted else None,
            csv_only=job.hosted,
            audit=audit,
            cancel=job.check,
            progress=lambda text: job.progress("inputs", text, 8),
        )
    products = Products(job)
    replay = {} if (job.path / "paired-request.json").is_file() else _replay(job)
    sources = _roster(job, replay)
    if cfg["product"] == "image":
        return _images(job, products, sources)
    job.warn(
        "Calibrated jump-only flags are retained. Inspect raw quality flags in the evidence before interpreting marginal signals."
    )
    result = catalog_curves(
        products.items,
        sources,
        limit=cfg["max_sources"],
        audit=audit,
        progress=lambda text: job.progress("photometry", text, job.percent),
        cancel=job.check,
        load_product=products.load,
        release_product=products.release,
        cache_dir=job.path / "matched",
        comparison_fields=replay.get("comparison_fields"),
    )
    products.finish()
    if not sources and result:
        save(job.path / "roster.json", [c.source for c in result])
    return result
