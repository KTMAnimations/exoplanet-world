"""Recompute Roman photometry and search on the union of compatible run ZIPs."""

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
    # Only the bounded replay reader handles ZIP members. Parent search rows
    # are checked for completeness and discarded before building the union.
    data, bundle_sha = replay_run._read_bundle(path)
    try:
        rows, search = replay_run._check_inputs(data, psf)
        run, config, provenance, manifest = (
            data[k] for k in ("run", "config", "provenance", "manifest")
        )
        recipe, audit = manifest["replay"], manifest["audit"]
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
        return parent, settings, search, _targets(recipe["roster"]), manifest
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
        parent, config, options, targets, manifest = _input(path, psf)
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


def combine(args):
    if args.cache.exists() and not args.cache.is_dir():
        raise ValueError("Supply a product cache directory.")
    frozen, settings, products = assemble(args.bundles, args.psf)
    pins = frozen["sha256"]
    sizes = {"flat": 0, "verified": 0, "missing": 0}
    missing = []
    for product in products:
        kind, _ = _cache_check(args.cache, product, pins[product.filename])
        sizes[kind] += product.size
        if kind == "missing":
            missing.append(product)
    summary = frozen["audit"]["combination"]
    key = digest(frozen)
    report = {
        **summary,
        **settings,
        "manifest_sha256": key,
        "inputs": [
            {k: v for k, v in origin.items() if k != "product_indices"}
            for origin in summary["inputs"]
        ],
        "product_bytes": sum(sizes.values()),
        "cached_bytes": sizes["flat"] + sizes["verified"],
        "transfer_bytes": sizes["missing"],
        "missing_products": len(missing),
    }
    if not args.execute:
        return {"preview": True, "combination": report}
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
    request = {
        **settings,
        "mode": "archive",
        "name": f"Combined {settings['program']} {settings['detector']} {settings['band']}",
        "max_exposures": len(products),
        "max_sources": len(recipe["roster"]),
        "watch": False,
        "catalog_checks": False,
    }
    run = ws.create(request, local=local)
    run = _execute(ws, run["id"], args.progress)
    if run["state"] == "complete":
        rev = revision_dir(ws.path(run["id"]), run["revision"])
        provenance = read(rev / "provenance.json")
        if (
            read(rev / "manifest.json")["sha256"] != pins
            or provenance.get("replay_sha256") != recipe["sha256"]
            or provenance["search"] != {k: recipe[k] for k in ("transit", "lensing")}
        ):
            raise RuntimeError(
                f"Run {run['id']} differs from the combined request. Check its provenance."
            )
    return {**run, "combination": {**report, "manifest_path": str(location)}}


def main(argv=None):
    parser = _Parser(
        prog="roman-combine",
        description="Preview a joint search from full WFI run ZIPs. Default is offline, with no new run.",
    )
    parser.add_argument("bundles", nargs="+", type=Path, metavar="RUN.zip")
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
        help="Create and execute a new combined WFI search.",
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
