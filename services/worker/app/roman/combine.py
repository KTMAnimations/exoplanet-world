"""Refit Roman WFI products across windows or after explicit exclusions."""

from __future__ import annotations

import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from . import archive, replay_run
from .analysis import settings as resolve_settings
from .campaign import _cache_check
from .cli import _Parser, _UsageError, _execute, _progress
from .config import utc_time
from .files import digest, read, revision_dir, save
from .models import identifier
from .pipeline import version_info
from .workspace import Workspace

_SCIENCE = (
    "program",
    "detector",
    "band",
    "product",
    "ramp_policy",
    "search",
    "min_period_days",
    "max_period_days",
    "min_snr",
)


def _targets(rows):
    """File identity belongs to the parent. Retain all scientific metadata."""
    targets = []
    for row in rows:
        metadata = dict(row.get("metadata", {}))
        metadata.pop("roster_sha256", None)
        targets.append({**row, "metadata": metadata})
    return sorted(targets, key=lambda row: row["source_id"])


def _input(path, psf):
    # Only the bounded replay reader handles ZIP members. Search rows are
    # comparison data only. Never feed parent measurements to the search.
    data, bundle_sha = replay_run._read_bundle(path)
    try:
        rows, search = replay_run._check_inputs(data, psf)
        run, config, provenance, manifest = (
            data[k] for k in ("run", "config", "provenance", "manifest")
        )
        recipe, audit = manifest["replay"], manifest["audit"]
        if "sensitivity" in audit or "sensitivity" in (provenance.get("audit") or {}):
            raise ValueError(
                "Use the original unmasked run exports. A sensitivity test can only be replayed."
            )
        settings = {key: config[key] for key in _SCIENCE if key in config}
        if not config["min_period_days"] < config["max_period_days"]:
            raise ValueError("Invalid original period interval.")
        effective = dict(zip(("transit", "lensing"), resolve_settings(config, search)))
        if digest(effective) != digest(search):
            raise ValueError(
                "The complete original search settings must be supported by this worker."
            )
        parent = {
            "run_id": run["id"],
            "data_kind": run["data_kind"],
            "time_systems": sorted({r["time_system"] for r in rows}),
            "revision": run["revision"],
            "bundle_sha256": bundle_sha,
            "provenance_sha256": digest(provenance),
            "selection": manifest["fingerprint"],
            "recipe_sha256": recipe["sha256"],
            "configuration_sha256": provenance["configuration_sha256"],
            "software_sha256": digest(provenance["software"]),
            "software_version": provenance["software"]["version"],
            "products": len(manifest["products"]),
            "coverage_confirmed": audit.get("complete") is True
            and audit.get("scan_complete") is True
            and not (
                audit.get("missing_products")
                or audit.get("absent_datasets")
                or audit.get("absent_visits")
                or audit.get("truncated")
                or audit.get("page_count_changes")
            ),
            "truncated": bool(audit.get("truncated")),
        }
        origin = {
            "source_run_id": run["id"],
            "source_revision": run["revision"],
            "bundle_sha256": bundle_sha,
            "extraction_sha256": replay_run._extraction(
                recipe["roster"], provenance, config
            ),
            "software": provenance["software"],
            "search": search,
            "rows": rows,
        }
        return parent, settings, search, manifest, origin
    except (
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        raise ValueError("Invalid run ZIP, product, or science metadata.") from exc


def assemble(paths, psf=None):
    """Validate the inputs and build a content-addressed selection without I/O to MAST."""
    if len(paths) < 2:
        raise ValueError("Supply at least two full WFI run exports.")
    software = digest(version_info())
    origins, products, hashes = {}, {}, {}
    for path in paths:
        parent, config, options, manifest, _ = _input(path, psf)
        targets = _targets(manifest["replay"]["roster"])
        identity = (parent["run_id"], parent["revision"])
        if identity in origins:
            raise ValueError("An input run and revision was supplied twice.")
        if not origins:
            settings, search, roster = config, options, targets
            psf_sha256 = manifest["replay"]["psf_sha256"]
        else:
            if config != settings or options != search:
                raise ValueError(
                    "Inputs must use the same program, detector, filter, product, image mask and search settings."
                )
            if targets != roster:
                raise ValueError(
                    "Target rosters differ. Supply identical source IDs, coordinates and stellar metadata."
                )
        members = []
        for item in manifest["products"]:
            product = archive.Product.from_dict(item)
            name = product.dataset
            pin = manifest["sha256"][product.filename]
            if (
                products.setdefault(name, product).revision != product.revision
                or hashes.setdefault(product.filename, pin) != pin
            ):
                raise ValueError(f"Conflicting metadata revisions or bytes for {name}.")
            members.append(name)
        parent["software_changed"] = parent["software_sha256"] != software
        origins[identity] = (parent, members)
        if len(products) > 100000:
            raise ValueError("The combined selection exceeds 100,000 exposures.")

    if len(set(hashes.values())) != len(products):
        raise ValueError("Different detector exposure IDs refer to identical bytes.")
    ordered = sorted(
        products.values(), key=lambda p: (utc_time(p.start_utc), p.dataset)
    )
    indices = {p.dataset: i for i, p in enumerate(ordered)}
    parents = [
        {**p, "product_indices": sorted(indices[k] for k in members)}
        for _, (p, members) in sorted(origins.items())
    ]
    calibrations = sorted({(p.calibration, p.crds_context) for p in ordered})
    summary = {
        "unique_products": len(ordered),
        "duplicate_products": sum(p["products"] for p in parents) - len(ordered),
        "sources": len(roster),
        "data_kind": parents[0]["data_kind"],
        "exposure_seconds": sum(p.exposure_s for p in ordered),
        "start_utc": ordered[0].start_utc,
        "end_utc": ordered[-1].end_utc,
        "span_days": (
            utc_time(ordered[-1].end_utc) - utc_time(ordered[0].start_utc)
        ).total_seconds()
        / 86400,
        "largest_gap_days": max(
            [0.0]
            + [
                (utc_time(b.start_utc) - utc_time(a.end_utc)).total_seconds() / 86400
                for a, b in zip(ordered, ordered[1:])
            ]
        ),
        "calibrations": [{"pipeline": v, "crds_context": c} for v, c in calibrations],
        "inputs": parents,
    }
    warnings = []
    if summary["data_kind"] == "commissioning":
        warnings.append(
            "Commissioning data. Check any signals on independent observations."
        )
    if any(p["time_systems"] != ["BJD_TDB"] for p in parents):
        warnings.append(
            "Some inputs lack barycentric times. Inspect the joint run's time standard before interpreting its epochs."
        )
    if not all(p["coverage_confirmed"] for p in parents):
        warnings.append(
            "At least one input has incomplete or unverified archive coverage."
        )
    if len(calibrations) > 1:
        warnings.append(
            "Calibration versions or reference contexts differ. Check for offsets between windows."
        )
    if len(ordered) == max(p["products"] for p in parents):
        warnings.append("The union adds no exposures beyond the largest input.")
    if any(p["software_changed"] for p in parents):
        warnings.append(
            "The current worker or its dependencies differ from at least one input."
        )
    summary["warnings"] = warnings

    # A fresh extraction must select its own references on the ordered union.
    # Never propagate a per-window comparison list, fitted signal or review.
    recipe = {
        "roster": roster,
        "max_sources": len(roster),
        "comparisons": None,
        "comparison_fields": None,
        "psf_sha256": psf_sha256,
        **search,
    }
    frozen = {
        "audit": {
            "combination": summary,
            "truncated": any(p["truncated"] for p in parents),
            "returned_products": len(ordered),
            "bytes": sum(p.size for p in ordered),
        },
        "products": [p.to_dict() for p in ordered],
        "sha256": hashes,
        "fingerprint": digest([p.revision for p in ordered]),
        "replay": {**recipe, "sha256": digest(recipe)},
    }
    return frozen, settings, ordered


def _exclusions(args):
    """Do not normalize IDs, expand patterns or infer any cut from the ZIP."""
    ids = list(args.exclude_dataset)
    if args.exclude_file:
        limit = 4 * 1024**2
        path = args.exclude_file[0].expanduser()
        if not path.is_file() or path.stat().st_size > limit:
            raise ValueError("Use a regular exclusion file of at most 4 MiB.")
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit or not raw:
            raise ValueError("Use a nonempty exclusion file of at most 4 MiB.")
        # Accept LF or CRLF only. A single terminal newline is optional.
        lines = raw.decode("ascii").replace("\r\n", "\n").removesuffix("\n")
        if lines.count("\n") >= 100000:
            raise ValueError("Too many exclusion IDs.")
        ids.extend(lines.split("\n"))
    if not 1 <= len(ids) <= 100000 or len(set(ids)) != len(ids):
        raise ValueError(
            "Specify 1 to 100,000 distinct exclusion IDs without duplicates."
        )
    return set(ids)


def _check_references(recipe, products, pins, product_kind):
    # Ingestion can accept older reference frames outside its current window.
    # Cross-check references against *all* known pins before dropping any.
    fields, comparisons = recipe["comparison_fields"], recipe["comparisons"]
    if product_kind == "image":
        from .acquisition import _saved_sources

        if fields is not None or not isinstance(comparisons, list):
            raise ValueError("Expected the original WFI image comparison list.")
        _saved_sources(comparisons)
        return

    from .ingest_seeds import ComparisonFields

    if comparisons is not None:
        raise ValueError("Unexpected image comparisons in a catalog run.")
    ComparisonFields._replay(fields)
    for field in fields:
        for name in ("anchor", "selected_from"):
            ref = field.get(name)
            if name == "selected_from" and ref is None:
                continue
            if not isinstance(ref, dict) or not isinstance(ref.get("dataset"), str):
                raise ValueError("Expected catalog reference exposure provenance.")
            p = products.get(ref["dataset"])
            if p and (
                ref.get("revision") != p.revision
                or ref.get("sha256") != pins[p.filename]
                or ref.get("uri") != p.uri
                or ref.get("ra_deg") != p.ra
                or ref.get("dec_deg") != p.dec
            ):
                raise ValueError(
                    "Catalog reference provenance differs from the original exposure."
                )


def _sensitivity(args):
    excluded = _exclusions(args)
    reason = (
        identifier(args.reason, "exclusion reason", 500)
        if args.reason is not None
        else "Manual sensitivity check. No reason supplied."
    )
    return select_subset(args.bundles[0], args.psf, excluded, reason)


def select_subset(bundle, psf, excluded: set[str], reason: str):
    """Verify the parent run and pin an explicitly requested subset."""
    baseline, settings, search, original, origin = _input(bundle, psf)
    # No completeness claims or coverage decisions inherited from the upload.
    baseline.pop("coverage_confirmed")
    baseline.pop("truncated")
    baseline["software_changed"] = baseline["software_sha256"] != digest(version_info())
    baseline["measurements_sha256"] = digest(origin["rows"])
    baseline["extraction_sha256"] = origin["extraction_sha256"]
    products = {
        p.dataset: p for p in map(archive.Product.from_dict, original["products"])
    }
    pins = original["sha256"]
    if len(set(pins.values())) != len(products):
        raise ValueError("Different detector exposure IDs refer to identical bytes.")
    # Each Product has already passed exact program, visit, detector and band validation.
    unknown = excluded - products.keys()
    if unknown:
        raise ValueError(
            f"Expected exact WFI IDs in the original run. Unknown ID {min(unknown)[:80]!r}."
        )
    if len(excluded) == len(products):
        raise ValueError("Exclusions would remove every exposure.")
    recipe = original["replay"]
    _check_references(recipe, products, pins, settings["product"])
    ordered = sorted(products.values(), key=lambda p: (p.start_utc, p.dataset))
    kept = [p for p in ordered if p.dataset not in excluded]
    removed = [
        {
            "dataset": p.dataset,
            "filename": p.filename,
            "revision": p.revision,
            "sha256": pins[p.filename],
            "start_utc": p.start_utc,
            "size": p.size,
        }
        for p in ordered
        if p.dataset in excluded
    ]
    fingerprint = digest([p.revision for p in kept])
    warnings = [
        "Intentional sensitivity test. The retained subset cannot establish archive completeness or independent confirmation.",
        "Original target and comparison positions can depend on excluded exposures. Photometry and ensemble corrections are refitted on the retained products.",
    ]
    if baseline["software_changed"]:
        warnings.append("The worker or its dependencies differ from the original run.")
    summary = {
        "method": "explicit_dataset_exclusion",
        "baseline": baseline,
        "reason": reason,
        "mask_sha256": digest(sorted(excluded)),
        "original_products": len(products),
        "retained_products": len(kept),
        "excluded_products": len(removed),
        "excluded": removed,
        "retained_selection": fingerprint,
        "sources": len(recipe["roster"]),
        "start_utc": kept[0].start_utc,
        "end_utc": kept[-1].end_utc,
        "warnings": warnings,
    }
    fixed = {
        k: recipe[k]
        for k in (
            "roster",
            "max_sources",
            "comparison_fields",
            "comparisons",
            "psf_sha256",
        )
    }
    fixed.update(search)
    frozen = {
        "audit": {
            "sensitivity": summary,
            "complete": False,
            "scan_complete": False,
            "returned_products": len(kept),
            "bytes": sum(p.size for p in kept),
        },
        "products": [p.to_dict() for p in kept],
        "sha256": {p.filename: pins[p.filename] for p in kept},
        "fingerprint": fingerprint,
        "replay": {**fixed, "sha256": digest(fixed)},
    }
    return frozen, settings, kept, origin


def combine(args):
    if args.cache.exists() and not args.cache.is_dir():
        raise ValueError("Supply a product cache directory.")
    if args.exclude_dataset or args.exclude_file:
        if len(args.bundles) != 1:
            raise _UsageError("Exclusions require exactly one full WFI run ZIP.")
        if len(args.exclude_file) > 1:
            raise _UsageError("Use one --exclude-file or repeat --exclude-dataset.")
        frozen, settings, products, origin = _sensitivity(args)
        mode = "sensitivity"
    else:
        if args.reason is not None:
            raise _UsageError("--reason requires explicit exposure exclusions.")
        frozen, settings, products = assemble(args.bundles, args.psf)
        mode, origin = "combination", None
    pins = frozen["sha256"]
    sizes = {"flat": 0, "verified": 0, "missing": 0}
    missing = []
    for product in products:
        kind, _ = _cache_check(args.cache, product, pins[product.filename])
        sizes[kind] += product.size
        if kind == "missing":
            missing.append(product)
    summary = frozen["audit"][mode]
    key = digest(frozen)
    report = {
        **summary,
        **settings,
        "manifest_sha256": key,
        "product_bytes": sum(sizes.values()),
        "cached_bytes": sizes["flat"] + sizes["verified"],
        "transfer_bytes": sizes["missing"],
        "missing_products": len(missing),
    }
    if mode == "combination":
        report["inputs"] = [
            {k: v for k, v in parent.items() if k != "product_indices"}
            for parent in summary["inputs"]
        ]
    if not args.execute:
        return {"preview": True, mode: report}
    if missing and not args.download:
        raise ValueError(
            f"Offline cache lacks {len(missing)} pinned products. Populate it or request bounded downloads."
        )
    if args.download and sizes["missing"] > args.max_bytes:
        raise ValueError(
            f"Need {sizes['missing']} product bytes. The cap is {args.max_bytes}. No downloads started."
        )
    for product in missing:
        pin = pins[product.filename]
        path = archive.download(
            product,
            args.cache,
            max_bytes=product.size,
            expected_sha256=pin,
            attempts=1,
            progress=_progress if args.progress else None,
        )
        if archive.download_receipt(path)["sha256"] != pin:
            raise ValueError(f"Downloaded bytes do not match {product.filename}.")

    ws = Workspace(args.workspace.expanduser())
    location = ws.root / ".combined" / (key + ".json")
    save(location, frozen, sync=True)
    recipe = frozen["replay"]
    local = {k: recipe[k] for k in ("transit", "lensing")}
    local.update(
        manifest=str(location),
        cache=str(args.cache),
        offline=True,
        workers=args.workers,
    )
    if args.psf:
        local["psf"] = str(args.psf)
    label = (
        f"Sensitivity {len(products)}/{summary['original_products']}"
        if origin
        else "Combined"
    )
    request = {
        **settings,
        "mode": "archive",
        "name": f"{label} {settings['program']} {settings['detector']} {settings['band']}",
        "max_exposures": len(products),
        "max_sources": recipe["max_sources"],
        "watch": False,
        "catalog_checks": False,
    }
    run = ws.create(request, local=local)
    if origin:
        # Use the ordinary replay verifier and one-to-one event comparison.
        # The request pins the retained subset. The search ledger is the full baseline.
        path = ws.path(run["id"])
        origin.update(
            request_sha256=digest([read(path / "config.json"), ws.options(path)]),
            manifest_sha256=key,
            recipe_sha256=recipe["sha256"],
            products_sha256=digest(pins),
            sensitivity=summary,
        )
        save(path / replay_run._ORIGIN, origin, sync=True)
    run = _execute(ws, run["id"], args.progress)
    if origin and "replay" in run:
        report["comparison"] = run.pop("replay")
    if run["state"] == "complete":
        rev = revision_dir(ws.path(run["id"]), run["revision"])
        provenance = read(rev / "provenance.json")
        if (
            read(rev / "manifest.json")["sha256"] != pins
            or provenance.get("replay_sha256") != recipe["sha256"]
            or provenance["search"] != {k: recipe[k] for k in ("transit", "lensing")}
        ):
            raise RuntimeError(
                f"Run {run['id']} differs from the {mode} request. Check its provenance."
            )
    return {**run, mode: {**report, "manifest_path": str(location)}}


def main(argv=None):
    parser = _Parser(
        prog="roman-combine",
        description="Combine multiple full WFI ZIPs, or refit one after explicit exposure exclusions. Default is offline preview.",
    )
    parser.add_argument("bundles", nargs="+", type=Path, metavar="RUN.zip")
    parser.add_argument(
        "--exclude-dataset",
        action="append",
        default=[],
        metavar="ID",
        help="Exclude exactly this WFI detector exposure for a sensitivity test. Repeat for each ID.",
    )
    parser.add_argument(
        "--exclude-file",
        action="append",
        default=[],
        type=Path,
        metavar="FILE",
        help="One ASCII file of exact WFI IDs, one per line, at most 4 MiB.",
    )
    parser.add_argument(
        "--reason", help="Record the reason for these exclusions, up to 500 characters."
    )
    parser.add_argument(
        "--cache",
        type=Path,
        required=True,
        metavar="DIR",
        help="Cache of the original pinned MAST products.",
    )
    parser.add_argument("--workspace", type=Path, default=Path("runtime/roman"))
    parser.add_argument(
        "--psf", type=Path, help="Original external PSF library, if used."
    )
    parser.add_argument(
        "--workers", type=int, default=1, help="Parallel source searches, 1 to 32."
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Create and execute a new WFI search.",
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="Allow missing products to be fetched once, subject to --max-bytes.",
    )
    parser.add_argument(
        "--max-bytes",
        type=int,
        help="Aggregate public product payload cap for --download.",
    )
    parser.add_argument(
        "--progress", action="store_true", help="Print JSON progress updates to stderr."
    )
    parser.add_argument("--pretty", action="store_true")
    try:
        args = parser.parse_args(argv)
        if not 1 <= args.workers <= 32:
            parser.error("Use 1 to 32 workers.")
        if args.download and (
            not args.execute or args.max_bytes is None or args.max_bytes < 0
        ):
            parser.error("Downloads require --execute and --max-bytes N >= 0.")
        if not args.download and args.max_bytes is not None:
            parser.error("Use --max-bytes only with --execute --download.")
        args.cache = args.cache.expanduser().resolve()
        args.psf = args.psf.expanduser().resolve() if args.psf else None
        with redirect_stdout(sys.stderr):
            result = combine(args)
        print(json.dumps(result, allow_nan=False, indent=2 if args.pretty else None))
        return int(result.get("state") == "failed")
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2 if isinstance(exc, _UsageError) else 1
