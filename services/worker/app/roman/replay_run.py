"""Offline-by-default reanalysis of a completed, byte-pinned Roman WFI run."""

from __future__ import annotations

import hashlib
import json
import math
import re
import stat
import zipfile
import zlib
from collections import defaultdict
from pathlib import Path

from .archive import Product
from .files import RUN_ID, digest, file_sha, optional, read, revision_dir, save
from .models import TIME_SYSTEMS, Source

_MIB = 1024**2
_LIMITS = {
    "run.json": _MIB,
    "config.json": _MIB,
    "manifest.json": 64 * _MIB,
    "provenance.json": 64 * _MIB,
    "results.json": 64 * _MIB,
}
# Only _LIMITS members are read. In particular no helper scripts, reviews,
# local file options or individually exported evidence bundles are imported.
_ALLOWED = set(_LIMITS) | {
    "poll.json",
    "paired.json",
    "target-origin.json",
    "warnings.json",
    "reviews.json",
    "review-history.jsonl",
    "predictions.json",
    "field.json",
    "coverage.json",
    "sources.json",
}
_SHA = re.compile("[a-f0-9]{64}")
_SIGNALS = {"transit", "single_dip", "microlensing", "short_lens"}
_FIELDS = (
    "source_id",
    "kind",
    "time_system",
    "epoch",
    "period_days",
    "duration_hours",
    "snr",
    "depth",
    "event_count",
    "usable",
    "total",
)
_ORIGIN = "replay-origin.json"
_REPORT = "replay-comparison.json"


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate JSON member in Roman run ZIP.")
        result[key] = value
    return result


def _float(value):
    number = float(value)
    _require(math.isfinite(number), "Non-finite number in Roman run ZIP.")
    return number


def _read_bundle(path: Path) -> tuple[dict, str]:
    """Never extract entries or interpret archive member names as local paths."""
    path = path.expanduser()
    _require(
        path.is_file() and path.stat().st_size <= 256 * _MIB,
        "Expected a regular run ZIP of at most 256 MiB.",
    )
    try:
        with path.open("rb") as raw, zipfile.ZipFile(raw) as archive:
            entries = {}
            for member in archive.infolist():
                name = member.filename
                _require(
                    member.orig_filename == name
                    and name in _ALLOWED
                    and name not in entries
                    and stat.S_IFMT(member.external_attr >> 16) in (0, stat.S_IFREG)
                    and not member.flag_bits & 1
                    and member.compress_type
                    in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                    "Unexpected, duplicated or unsupported entry. Use the full Roman run ZIP.",
                )
                entries[name] = member
            _require(
                _LIMITS.keys() <= entries.keys(),
                "Missing run data. Export a completed WFI run ZIP.",
            )
            remaining = 128 * _MIB
            data = {}
            for name, limit in _LIMITS.items():
                info = entries[name]
                _require(
                    0 < info.file_size <= min(remaining, limit),
                    f"Invalid size of {name} in Roman run ZIP.",
                )
                remaining -= info.file_size
                with archive.open(info) as stream:
                    content = stream.read(info.file_size + 1)
                _require(len(content) == info.file_size, "Truncated Roman run ZIP.")
                data[name[:-5]] = json.loads(
                    content.decode("utf-8"),
                    object_pairs_hook=_unique,
                    parse_constant=_float,
                    parse_float=_float,
                )
            raw.seek(0)
            return data, hashlib.file_digest(raw, "sha256").hexdigest()
    except (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        RecursionError,
        UnicodeError,
        json.JSONDecodeError,
    ) as exc:
        raise ValueError("Unreadable Roman run ZIP or invalid JSON.") from exc


def _search_values(rows):
    """Retain search measurements only. Reviews, disposition and IDs may change."""
    values = []
    grouped = defaultdict(int)
    for row in rows:
        source, kind = row["source_id"], row["kind"]
        _require(
            isinstance(source, str)
            and kind in _SIGNALS | {"no_signal", "failed"}
            and row["time_system"] in TIME_SYSTEMS,
            "Invalid Roman search ledger.",
        )
        grouped[source] += 1
        _require(grouped[source] <= 256, "Too many results for one source.")
        if kind in _SIGNALS:
            for key in (
                ("epoch", "duration_hours", "period_days")
                if kind == "transit"
                else ("epoch", "duration_hours")
            ):
                _require(
                    type(row[key]) in (int, float) and 1e-12 <= row[key] < 1e8,
                    "Invalid event timing in Roman search ledger.",
                )
        entry = {key: row.get(key) for key in _FIELDS}
        _require(
            all(
                value is None or type(value) in (int, float)
                for key, value in entry.items()
                if key not in ("kind", "source_id", "time_system")
            ),
            "Invalid measurement in Roman search ledger.",
        )
        _require(
            all(
                entry[key] is None
                or (type(entry[key]) is int and 0 <= entry[key] <= 10**9)
                for key in ("event_count", "usable", "total")
            ),
            "Invalid count in Roman search ledger.",
        )
        values.append(entry)
    # Sorting all measurements breaks ties independently of ranking and IDs.
    return sorted(values, key=lambda r: tuple((r[k] is None, r[k]) for k in _FIELDS))


def _extraction(roster, provenance, cfg):
    return digest(
        {
            "roster": roster,
            "comparisons": provenance.get("comparisons"),
            "comparison_fields": provenance.get("ingestion", {}).get(
                "comparison_fields"
            ),
            "psf_sha256": provenance.get("psf_sha256"),
            "ramp_policy": cfg.get("ramp_policy"),
        }
    )


def _verify_products(manifest, cfg, provenance, counts):
    # Product.from_dict verifies the archive URI, product name and metadata
    # revision. The independent byte pins are checked again while acquiring.
    products = [Product.from_dict(row) for row in manifest["products"]]
    if "datasets" in cfg:
        from .archive import dataset_visits

        _require(
            cfg["mode"] == "archive", "Only archive runs can select exact detector IDs."
        )
        dataset_visits(
            cfg["program"], cfg["detector"], cfg["band"], cfg["datasets"], cfg["visits"]
        )
        _require(
            {p.dataset for p in products} <= set(cfg["datasets"]),
            "The manifest includes unrequested detector exposures.",
        )
    hashes = manifest["sha256"]
    _require(
        0 < len(products) == counts["exposures"] <= cfg["max_exposures"]
        and len(products) == len({p.dataset for p in products})
        and set(hashes) == {p.filename for p in products}
        and all(_SHA.fullmatch(hashes[p.filename]) for p in products),
        "Each unique product must have a recorded SHA-256 pin.",
    )
    _require(
        digest([p.revision for p in products])
        == manifest["fingerprint"]
        == provenance["selection"],
        "Archive selection fingerprint mismatch.",
    )
    receipts = {r["filename"]: r for r in provenance["receipts"]}
    _require(
        len(receipts) == len(provenance["receipts"]) == len(products),
        "Missing or repeated product receipt.",
    )
    for p in products:
        receipt = receipts[p.filename]
        _require(
            (p.program, p.detector, p.band, p.kind)
            == tuple(cfg[k] for k in ("program", "detector", "band", "product"))
            and (receipt["revision"], receipt["size"], receipt["sha256"])
            == (p.revision, p.size, hashes[p.filename]),
            "The selected WFI products do not match the configuration and recorded receipts.",
        )


def _check_inputs(data, psf):
    from .analysis import settings
    from .config import Settings

    run, cfg, manifest, provenance = (
        data[k] for k in ("run", "config", "manifest", "provenance")
    )
    _require(
        run["mode"] in {"commissioning", "archive"}
        and run["mode"] == cfg["mode"]
        and run["data_kind"] in {"science", "commissioning"}
        and run["data_kind"]
        == provenance["data_kind"]
        == ("commissioning" if cfg["program"] in {1018, 1054} else "science")
        and RUN_ID.fullmatch(run["id"])
        and run["state"] in {"complete", "waiting"}
        and run["progress"] == 100
        and type(run["revision"]) is int
        and run["revision"] > 0,
        "Replay requires a completed Roman WFI archive or commissioning run.",
    )
    Settings.model_validate(cfg)
    _require(
        {"name", "search", "product", "min_snr", "min_period_days", "max_period_days"}
        <= cfg.keys()
        and (cfg["product"] != "image" or "ramp_policy" in cfg)
        and "sources_csv" not in cfg
        and "light_curve_csv" not in cfg
        and digest(cfg) == provenance["configuration_sha256"],
        "Invalid configuration or mismatched checksum.",
    )
    recipe = manifest.get("replay")
    _require(
        isinstance(recipe, dict) and isinstance(manifest.get("audit"), dict),
        "Missing replay settings. Export the full run again with a current worker.",
    )
    _require(
        digest({k: v for k, v in recipe.items() if k != "sha256"})
        == recipe.get("sha256"),
        "Replay settings checksum mismatch.",
    )
    _require(
        recipe["max_sources"] == cfg["max_sources"]
        and isinstance(recipe["roster"], list)
        and 1 <= len(recipe["roster"]) <= cfg["max_sources"],
        "Invalid saved source roster or limit.",
    )
    sources = [Source(**row) for row in recipe["roster"]]
    positions = {s.source_id: (s.ra_deg, s.dec_deg) for s in sources}
    _require(
        len(positions) == len(sources) and all(s.ra_deg is not None for s in sources),
        "Replay requires a unique roster with sky positions.",
    )
    _require(
        recipe["comparisons"] == provenance.get("comparisons")
        and recipe["comparison_fields"]
        == provenance.get("ingestion", {}).get("comparison_fields"),
        "The reference stars do not match the saved analysis.",
    )
    _require(
        recipe["psf_sha256"] == provenance.get("psf_sha256"),
        "Inconsistent recorded PSF checksum.",
    )
    if recipe["psf_sha256"] is not None:
        _require(
            cfg["product"] == "image"
            and psf
            and psf.is_file()
            and file_sha(psf) == recipe["psf_sha256"],
            "Supply the original matching PSF library with --psf FILE.",
        )
    elif psf:
        raise ValueError("This run did not use an external PSF. Omit --psf.")

    counts = run["counts"]
    _verify_products(manifest, cfg, provenance, counts)
    original = provenance["search"]
    search = {key: original[key] for key in ("transit", "lensing")}
    for key, actual in search.items():
        _require(
            isinstance(actual, dict)
            and actual
            and all(k in actual and actual[k] == v for k, v in recipe[key].items()),
            "The saved search settings disagree with the recorded analysis.",
        )
    settings(cfg, search)  # Reject unsupported options before creating a new run.
    rows = _search_values(data["results"])
    _require(
        {row["source_id"] for row in rows} == positions.keys()
        and all(
            positions[row["source_id"]] == (row["ra_deg"], row["dec_deg"])
            for row in data["results"]
        )
        and counts["sources"] == counts["searched"] == len(positions)
        and counts["signals"] == sum(row["kind"] in _SIGNALS for row in rows),
        "The original ledger does not account for the full target list.",
    )
    software = provenance["software"]
    _require(
        isinstance(software["version"], str)
        and isinstance(software["modules"], dict)
        and isinstance(software["source_sha256"], dict)
        and all(isinstance(v, str) for v in software["modules"].values())
        and all(_SHA.fullmatch(v) for v in software["source_sha256"].values()),
        "Missing software provenance.",
    )
    return rows, search


def create_replay(
    ws, bundle: Path, *, cache: Path, psf: Path | None = None, download=False, workers=1
):
    """Save trusted local paths and a frozen selection before queueing."""
    if ws.hosted:
        raise ValueError("Run replay is a local command.")
    cache = cache.expanduser()
    psf = psf.expanduser() if psf else None
    _require(
        cache.is_dir() or (download and not cache.exists()),
        "Supply an existing product cache or use --download to populate one.",
    )
    data, bundle_sha = _read_bundle(bundle)
    try:
        rows, search = _check_inputs(data, psf)
        key = digest(data["manifest"])
    except (
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        raise ValueError(
            "Missing or invalid run, replay, science or product metadata."
        ) from exc
    run, manifest, cfg = data["run"], data["manifest"], data["config"]
    # Store only data, never a path supplied by a bundle. Every resumed
    # analysis can reopen this manifest even if the ZIP has been moved.
    pinned = ws.root / ".replay" / (key + ".json")
    save(pinned, manifest, sync=True)
    request = {
        k: v
        for k, v in cfg.items()
        if k not in {"start_utc", "end_utc", "visits", "datasets", "ra_deg", "dec_deg"}
    }
    request.update(
        name=("Replay " + cfg["name"])[:80], watch=False, catalog_checks=False
    )
    local = {
        "cache": str(cache),
        "manifest": str(pinned),
        "offline": not download,
        "workers": workers,
        **search,
    }
    if psf:
        local["psf"] = str(psf)
    replay = ws.create(request, local=local)
    path = ws.path(replay["id"])
    origin = {
        "request_sha256": digest([read(path / "config.json"), ws.options(path)]),
        "source_run_id": run["id"],
        "source_revision": run["revision"],
        "bundle_sha256": bundle_sha,
        "manifest_sha256": key,
        "recipe_sha256": manifest["replay"]["sha256"],
        "extraction_sha256": _extraction(
            manifest["replay"]["roster"], data["provenance"], cfg
        ),
        "products_sha256": digest(manifest["sha256"]),
        "software": data["provenance"]["software"],
        "search": search,
        "rows": rows,
    }
    save(path / _ORIGIN, origin, sync=True)
    return replay


def verify_replay(ws, run_id):
    path = ws.path(run_id)
    origin = optional(path / _ORIGIN)
    if origin:
        local = ws.options(path)
        _require(
            digest([read(path / "config.json"), local]) == origin.get("request_sha256"),
            "The saved replay request has changed.",
        )
        saved = read(Path(local["manifest"]))
        _require(
            digest(saved) == origin["manifest_sha256"],
            "The pinned replay manifest has changed.",
        )
        psf_hash = file_sha(Path(local["psf"])) if local.get("psf") else None
        _require(
            psf_hash == saved["replay"]["psf_sha256"],
            "The pinned replay PSF library has changed.",
        )
    return origin


def _match_distance(original, found):
    half_width = min(original["duration_hours"], found["duration_hours"]) / 48
    shift = abs(found["epoch"] - original["epoch"])
    if original["kind"] == "transit":
        period = original["period_days"]
        delta = abs(found["period_days"] - period)
        if delta > 0.001 * period:
            return None
        shift = abs(math.remainder(shift, period)) + delta * max(
            1, (original["event_count"] or 0) - 1
        )
    return shift / half_width if shift <= half_width else None


def _compare(original, found):
    """One-to-one assignments, with priority given to exact numerical repeats."""
    from scipy.optimize import linear_sum_assignment
    import numpy as np

    groups = defaultdict(lambda: ([], []))
    for i, rows in enumerate((original, found)):
        for row in rows:
            if row["kind"] in _SIGNALS:
                groups[row["source_id"], row["kind"], row["time_system"]][i].append(row)
    matches, missing, additional = [], [], []
    for before, after in groups.values():
        # Each group is limited to 256 rows. A missing detection therefore
        # dominates all approximate matches, which dominate timing offsets.
        cost = np.full((len(before), len(after)), 1e6)
        for i, a in enumerate(before):
            for j, b in enumerate(after):
                distance = _match_distance(a, b)
                if distance is not None:
                    cost[i, j] = 0 if a == b else 1000 + distance
        ii, jj = linear_sum_assignment(cost)
        pairs = {int(i): int(j) for i, j in zip(ii, jj) if cost[i, j] < 1e6}
        matches.extend(
            {
                "original": before[i],
                "replayed": after[j],
                "identical": before[i] == after[j],
            }
            for i, j in pairs.items()
        )
        missing.extend(a for i, a in enumerate(before) if i not in pairs)
        additional.extend(b for j, b in enumerate(after) if j not in pairs.values())
    return {
        "summary": {
            "original_signals": len(matches) + len(missing),
            "recovered": len(matches),
            "identical": sum(m["identical"] for m in matches),
            "missing": len(missing),
            "additional": len(additional),
            "same_search_values": original == found,
        },
        "matches": matches,
        "missing": missing,
        "additional": additional,
    }


def _software_changes(before, after):
    return {
        "original_version": before["version"],
        "current_version": after["version"],
        "package_changes": {
            name: {
                "original": before["modules"].get(name),
                "current": after["modules"].get(name),
            }
            for name in sorted(set(before["modules"]) | set(after["modules"]))
            if before["modules"].get(name) != after["modules"].get(name)
        },
        "changed_files": [
            name
            for name in sorted(
                set(before["source_sha256"]) | set(after["source_sha256"])
            )
            if before["source_sha256"].get(name) != after["source_sha256"].get(name)
        ],
    }


def with_comparison(ws, run_id, run, *, origin=None):
    path = ws.path(run_id)
    if not run.get("revision") or not (path / _ORIGIN).exists():
        return run
    rev = revision_dir(path, run["revision"])
    report = optional(rev / _REPORT)
    if report is None and origin and run["state"] == "complete":
        provenance = read(rev / "provenance.json")
        manifest = read(rev / "manifest.json")
        _require(
            digest(manifest["sha256"]) == origin["products_sha256"]
            and provenance.get("replay_sha256") == origin["recipe_sha256"],
            "Cannot compare results. The replay selection or extraction settings changed.",
        )
        report = _compare(origin["rows"], _search_values(read(rev / "index.json")))
        report["summary"].update(
            source_run_id=origin["source_run_id"],
            source_revision=origin["source_revision"],
            bundle_sha256=origin["bundle_sha256"],
            software=_software_changes(origin["software"], provenance["software"]),
            same_search_settings=provenance["search"] == origin["search"],
            same_extraction_settings=_extraction(
                read(path / "roster.json"), provenance, read(path / "config.json")
            )
            == origin["extraction_sha256"],
        )
        # A fresh exclusion run compares a deliberate subset against the full
        # parent. Replaying that subset later compares like-for-like instead.
        sensitivity = origin.get("sensitivity")
        if (
            isinstance(sensitivity, dict)
            and sensitivity.get("method") == "explicit_dataset_exclusion"
        ):
            report["summary"]["method"] = sensitivity["method"]
            report["sensitivity"] = sensitivity
        save(rev / _REPORT, report, sync=True)
    if report:
        return {
            **run,
            "replay": {**report["summary"], "comparison_path": str(rev / _REPORT)},
        }
    return run
