#!/usr/bin/env python3
"""Blind search on a hash-selected sample of independently catalogued TESS EBs.

Only the published EB signal, including explicitly scored half/double aliases,
is labelled nonplanetary. Other signals on an EB host are not negative labels.
Ephemerides are scoring inputs only. No application queue or observations used.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from functools import partial
import importlib.util
import json
import multiprocessing
from pathlib import Path
import re
import sys

BENCH = None
CATALOG = "https://archive.stsci.edu/hlsps/tess-ebs/hlsp_tess-ebs_tess_lcf-ffi_s0001-s0026_tess_v1.0_cat.csv"


def load(harness):
    global BENCH
    if BENCH is None:
        spec = importlib.util.spec_from_file_location("eb_catalog_harness", harness)
        BENCH = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = BENCH
        spec.loader.exec_module(BENCH)
    return BENCH


def initialize(harness, source, root, name):
    load(harness).initialize(source, root, name)


def run(host, root):
    return BENCH.run_host(host, root)


def numeric(row, key):
    import math
    try:
        value = float(row[key])
        return value if math.isfinite(value) else None
    except (ValueError, TypeError, KeyError):
        return None


def reference(row, tic):
    period, epoch, width = numeric(row, "period"), numeric(row, "bjd0"), numeric(row, "prim_width_pf")
    # Table 1 of Prša et al. specifies bjd0 as BJD - 2457000. The MAST
    # README abbreviates it as BJD, while the CSV contains the reduced values.
    if epoch is not None and not 0 < epoch < 100000:
        raise ValueError("Published EB epoch no longer follows the documented BTJD convention.")
    duration = width * period * 24 if width is not None and period is not None and 0 < width < 1 and period > 0 else None
    return {"toi": f'EB:{tic}:{row["signal_id"]}', "tfopwg_disp": "EB", "pl_orbper": period,
        "pl_tranmid": epoch + 2457000 if epoch is not None else None, "pl_trandurh": duration,
        "reference_source": CATALOG, "epoch_definition_source": "https://arxiv.org/html/2110.13382#S6.T1",
        "reference_kind": "Published primary eclipsing-binary signal; not a whole-star negative label", "catalog_row": row}


def cohort(root, count, bench):
    import requests
    manifest = root / "eb-cohort-manifest.json"
    if manifest.exists():
        saved = json.loads(manifest.read_text())
        if saved["requested_hosts"] != count or saved["selection_script_sha256"] != bench.digest(Path(__file__).read_bytes()):
            raise ValueError("Existing EB cohort has a different selection. Use a separate experiment root.")
        return saved["hosts"]
    path = root / "tess-ebs-cat.csv"
    if not path.exists():
        response = requests.get(CATALOG, timeout=(10, 60))
        response.raise_for_status()
        path.write_bytes(response.content)
    rows = list(csv.DictReader(path.open()))
    if not rows or not {"tess_id", "signal_id", "period", "bjd0", "sectors", "prim_width_pf"} <= rows[0].keys():
        raise ValueError("Unexpected published EB catalog schema.")
    excluded = {str(int(r["tid"])) for r in json.loads((root / "toi-roster.json").read_text())}
    background = root / "control-cohort-manifest.json"
    if background.exists():
        excluded.update(h["tic"] for h in json.loads(background.read_text())["hosts"])
    grouped = defaultdict(list)
    for row in rows:
        tic = str(int(row["tess_id"]))
        if tic not in excluded:
            grouped[tic].append(row)
    order = sorted(grouped, key=lambda tic: bench.digest((bench.SEED + ":independent-eb:" + tic).encode()))[:count]
    hosts = []
    for tic in order:
        references, sectors = [], set()
        for row in grouped[tic]:
            # The published polychain width is in phase units. Missing width is
            # unscorable; no guessed transit duration or stellar value is used.
            references.append(reference(row, tic))
            sectors.update(int(n) for n in re.findall(r"\d+", row["sectors"]) if 1 <= int(n) <= 26)
        hosts.append({"tic": tic, "partition": bench.partition(tic), "references": references, "catalog_sectors": sorted(sectors)})
    prepared = bench.prepare(root, hosts, 1)
    from app.discovery import archive
    products = defaultdict(list)
    ids = [h["tic"] for h in hosts]
    for offset in range(0, len(ids), 50):
        key = bench.digest(json.dumps(ids[offset:offset + 50]).encode())
        for row in json.loads((root / "catalogs" / (key + ".json")).read_text()):
            if archive.valid_light_curve(row):
                products[str(int(row["target_name"]))].append(row)
    for host in prepared:
        selected = sorted(set(host["catalog_sectors"]) & set(host["available_sectors"]))[-1:]
        host.update(selected_sectors=selected,
                    omitted_sectors=[s for s in host["available_sectors"] if s not in selected],
                    products=archive.select_manifest_products(products[host["tic"]], host["tic"], selected) if selected else [])
    bench.write(manifest, {"schema": 1, "requested_hosts": count, "selected_hosts": len(prepared),
        "seed": bench.SEED, "catalog_url": CATALOG, "catalog_sha256": bench.digest(path.read_bytes()),
        "selection_script_sha256": bench.digest(Path(__file__).read_bytes()), "hosts": prepared,
        "selection": "TIC hash before flux inspection, excluding all TOI and background-cohort hosts; latest supported sector among the catalog's sectors 1–26. All selected hosts retained, including unavailable/unscorable cases.",
        "label_scope": "Only the published primary eclipse ephemeris is nonplanetary. Secondary-only and other unmatched peaks are unlabelled. The sample is selected 2-minute targets, not representative of all TESS stars.",
        "epoch_conversion": "BJD = bjd0 + 2457000, per Prša et al. Table 1. Primary duration = prim_width_pf * period * 24 hours; missing width remains unscorable.",
        "citation": "Prša et al. 2022, ApJS 258, 16; MAST DOI 10.17909/t9-9gm4-fx30; CC BY 4.0"})
    return prepared


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--harness", type=Path, default=Path(__file__).with_name("benchmark-discovery-catalog.py"))
    parser.add_argument("--hosts", type=int, default=2000)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--name", default="eb-baseline")
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    if not args.name.replace("-", "").isalnum() or not 1 <= args.hosts <= 10000 or not 1 <= args.workers <= 8:
        parser.error("Use a simple experiment name, a bounded cohort, and 1–8 workers.")
    args.root.mkdir(parents=True, exist_ok=True)
    bench = load(args.harness)
    bench.initialize(args.source, args.root, args.name)
    hosts = cohort(args.root, args.hosts, bench)
    bench.write(args.root / (args.name + "-hosts.json"), hosts)
    descriptor = {"schema": 1, "cohort_sha256": bench.digest((args.root / "eb-cohort-manifest.json").read_bytes()),
        "harness_sha256": bench.digest(args.harness.read_bytes()), "selection_script_sha256": bench.digest(Path(__file__).read_bytes()),
        "source_files": {p.name: bench.digest(p.read_bytes()) for p in sorted((args.source / "services/worker/app/discovery").glob("*.py"))},
        "search": bench.SEARCH, "per_target_budget": {"cpu_seconds": 900, "wall_seconds": 1200}}
    settings = args.root / (args.name + "-settings.json")
    if settings.exists() and json.loads(settings.read_text()) != descriptor:
        raise ValueError("Existing EB experiment source/settings changed.")
    bench.write(settings, descriptor)
    if args.prepare_only:
        print(f"Prepared {len(hosts)} independently labelled EB hosts; no science executed.", flush=True)
        return
    path = args.root / (args.name + ".jsonl")
    done = {json.loads(line)["tic"] for line in path.open()} if path.exists() else set()
    with multiprocessing.get_context("spawn").Pool(processes=args.workers, initializer=initialize,
            initargs=(args.harness, args.source, args.root, args.name), maxtasksperchild=8) as pool, path.open("a") as output:
        for record in pool.imap_unordered(partial(run, root=args.root), [h for h in hosts if h["tic"] not in done], chunksize=1):
            output.write(json.dumps(record, allow_nan=False) + "\n")
            output.flush()
            print(record["tic"], record["state"], round(record["seconds"], 2), flush=True)


if __name__ == "__main__":
    main()
