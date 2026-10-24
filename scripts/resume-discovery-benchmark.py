#!/usr/bin/env python3
"""Resume an immutable benchmark with separately fingerprinted execution reuse.

The original run_host function, search, inputs, scorer and thresholds stay in
their original snapshot. Only guarded SES window reuse and a disabled optional
search cache differ. Prior complete outcomes, including failures, are retained.
Mixed execution timings must not be pooled as a uniform speed benchmark.
"""
from __future__ import annotations

import argparse
from functools import partial
import hashlib
import importlib.util
import json
import multiprocessing
import os
from pathlib import Path
import sys

BENCH = None
EXECUTION = None


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


def initialize(harness, accelerator, source, root, name, execution):
    global BENCH, EXECUTION
    BENCH = module("frozen_catalog_benchmark", harness)
    # Only the child initializes: avoid increasing niceness in both parent and
    # child. The original environment/thread limits and work root are retained.
    BENCH.initialize(source, root, name)
    fast = module("benchmark_ses_execution", accelerator)
    if not fast.UPSTREAM_MATCHES:
        raise RuntimeError("The pinned LEO upstream method changed; do not activate execution reuse.")
    import leo_vetter.main
    from app.discovery import search_cache
    leo_vetter.main.TCELightCurve = fast.DiscoveryLightCurve
    search_cache.cached_enhanced_search = lambda c, k, o, p, compute: compute(c, k, o, p)
    capacity = BENCH.capacity
    def bounded_capacity(*args, **kwargs):
        # A concurrently bounded cache can evict between rglob and stat. Retry
        # the existing capacity calculation, retaining its 80GB/20GiB limits.
        for attempt in range(3):
            try:
                return capacity(*args, **kwargs)
            except FileNotFoundError:
                if attempt == 2:
                    raise
    BENCH.capacity = bounded_capacity
    EXECUTION = execution


def run(host, root):
    record = BENCH.run_host(host, root)
    record["execution"] = EXECUTION
    return record


def completed(path, repair=False):
    done, end = set(), 0
    if not path.exists():
        return done
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                if repair:
                    tail = path.with_name(path.name + ".partial-" + hashlib.sha256(line).hexdigest()[:16])
                    tail.write_bytes(line)
                    with path.open("r+b") as destination:
                        destination.truncate(end)
                break
            row = json.loads(line)
            if row["tic"] in done:
                raise ValueError("Duplicate complete host outcome; inspect rather than overwrite.")
            done.add(row["tic"])
            end += len(line)
    return done


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--catalog-harness", type=Path, required=True)
    parser.add_argument("--ses-accelerator", type=Path, required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--workers", type=int, required=True)
    parser.add_argument("--previous-pid", type=int)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    if not args.name.replace("-", "").isalnum() or not 1 <= args.workers <= 8:
        parser.error("Use a simple name and 1–8 workers.")
    if args.previous_pid:
        try:
            os.kill(args.previous_pid, 0)
        except ProcessLookupError:
            pass
        else:
            parser.error("The previous benchmark parent is still live; never run two writers.")
    settings_path = args.root / (args.name + "-settings.json")
    settings = json.loads(settings_path.read_text())
    sources = {p.name: digest(p) for p in sorted((args.source / "services/worker/app/discovery").glob("*.py"))}
    if sources != settings["source_files"]:
        parser.error("Frozen scientific source changed.")
    harness = module("checked_frozen_catalog_benchmark", args.catalog_harness)
    if harness.SEARCH != settings["search"]:
        parser.error("Original search settings changed.")
    if args.name == "controls-baseline":
        manifest = args.root / "control-cohort-manifest.json"
        if digest(manifest) != settings["cohort_sha256"] or digest(args.catalog_harness) != settings["catalog_harness_sha256"]:
            parser.error("Original control cohort/harness changed.")
        hosts = json.loads(manifest.read_text())["hosts"]
    else:
        hosts = json.loads((args.root / (args.name + "-hosts.json")).read_text())
        canonical = json.dumps(hosts, sort_keys=True, separators=(",", ":")).encode()
        if hashlib.sha256(canonical).hexdigest() != settings["hosts_sha256"] or digest(args.catalog_harness) != settings["harness_sha256"]:
            parser.error("Original host manifest/harness changed.")
    output = args.root / (args.name + ".jsonl")
    done = completed(output, repair=not args.validate_only)
    if not done <= {h["tic"] for h in hosts}:
        parser.error("Existing outcomes contain an undeclared host.")
    remaining = [h for h in hosts if h["tic"] not in done]
    execution = {"version": "equivalent-ses-execution-1", "wrapper_sha256": digest(Path(__file__)),
        "original_harness_sha256": digest(args.catalog_harness), "ses_accelerator_sha256": digest(args.ses_accelerator),
        "original_settings_sha256": digest(settings_path), "optional_search_cache": "disabled; unchanged numerical function",
        "scientific_policy": "Original immutable run_host, search, thresholds, inputs and scorer; upstream-guarded LEO get_SES_MES only.",
        "timing_scope": "Execution differs from prior records; do not combine timing measurements as one implementation."}
    print(f"Validated {len(hosts)} hosts; preserving {len(done)} complete outcomes; {len(remaining)} remain.", flush=True)
    if args.validate_only:
        return
    descriptor = args.root / (args.name + "-execution-reuse.json")
    if descriptor.exists() and json.loads(descriptor.read_text()) != execution:
        parser.error("Execution reuse descriptor changed; inspect the existing run.")
    harness.write(descriptor, execution)
    with multiprocessing.get_context("spawn").Pool(processes=args.workers, initializer=initialize,
            initargs=(args.catalog_harness, args.ses_accelerator, args.source, args.root, args.name, execution),
            maxtasksperchild=8) as pool, output.open("a") as stream:
        for record in pool.imap_unordered(partial(run, root=args.root), remaining, chunksize=1):
            stream.write(json.dumps(record, allow_nan=False) + "\n")
            stream.flush()
            print(record["tic"], record["state"], round(record["seconds"], 2), flush=True)


if __name__ == "__main__":
    main()
