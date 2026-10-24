#!/usr/bin/env python3
"""One bounded operational retry, kept separate from immutable first-pass results.

Selection uses only execution state/error, never recovery, labels or vetting.
Scientific failures, insufficient data and CPU/wall-budget failures are not retried.
The effective dataset keeps every original host and records both attempts.
"""
from __future__ import annotations

import argparse
from collections import Counter
from functools import partial
import hashlib
import importlib.util
import json
import multiprocessing
from pathlib import Path
import sys

REUSE = None
SELECTION = "one-operational-retry-1"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def rows(path):
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                raise ValueError("Incomplete outcome record; wait for the writer before retry/materialization.")
            yield json.loads(line)


def retryable(error, root):
    if error.startswith("ArchiveError:") and "mast.stsci.edu could not be reached" in error:
        return True
    if error.startswith(("ConnectionError:", "ConnectTimeout:", "ReadTimeout:", "SSLError:")):
        return True
    # Restrict vanished files to the owned bounded cache, never missing source.
    owned = str(root / "runtime/discovery") + "/"
    return error.startswith("FileNotFoundError:") and owned in error and any(
        part in error for part in ("/cache/", "/artifacts/search-cache/"))


def cohort(root, name):
    path = root / (name + "-hosts.json")
    if path.exists():
        return json.loads(path.read_text())
    if name == "controls-baseline":
        return json.loads((root / "control-cohort-manifest.json").read_text())["hosts"]
    raise ValueError("Missing frozen host manifest.")


def select(root, name, hosts):
    by_tic = {h["tic"]: h for h in hosts}
    seen, selected = set(), []
    for row in rows(root / (name + ".jsonl")):
        tic = row["tic"]
        if tic in seen or tic not in by_tic:
            raise ValueError("Duplicate or undeclared host outcome.")
        seen.add(tic)
        if row["state"] == "failed" and retryable(row.get("error", ""), root):
            selected.append({**by_tic[tic], "operational_retry": {"policy": SELECTION, "attempt": 1,
                "first_pass_state": row["state"], "first_pass_error": row.get("error"),
                "first_pass_input_sha256": [item["sha256"] for item in row.get("inputs", [])]}})
    if seen != set(by_tic):
        raise ValueError("Wait for all declared first-pass outcomes before selecting retries.")
    return selected


def initialize(config):
    global REUSE
    spec = importlib.util.spec_from_file_location("operational_retry_execution", config["reuse"])
    REUSE = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = REUSE
    spec.loader.exec_module(REUSE)
    if config["native_ses"]:
        REUSE.BENCH = REUSE.module("frozen_retry_catalog_benchmark", Path(config["harness"]))
        REUSE.BENCH.initialize(Path(config["source"]), Path(config["root"]), config["name"] + "-operational-retry")
        from app.discovery import search_cache
        search_cache.cached_enhanced_search = lambda c, k, o, p, compute: compute(c, k, o, p)
        REUSE.EXECUTION = config["execution"]
    else:
        REUSE.initialize(Path(config["harness"]), Path(config["accelerator"]), Path(config["source"]),
                         Path(config["root"]), config["name"] + "-operational-retry", config["execution"])


def run(host, root):
    result = REUSE.run(host, root)
    original = host["operational_retry"]["first_pass_input_sha256"]
    current = [item["sha256"] for item in result.get("inputs", [])]
    if original and current and original != current:
        result["state"] = "failed"
        result["error"] = "InputMismatch: Public product bytes changed since the first pass; new scientific outcomes are excluded."
        result.pop("candidates", None)
        result.pop("analysis_lanes", None)
        result["scores"] = []
    return result


def materialize(root, name, output_name):
    descriptor = root / (name + "-operational-retry-settings.json")
    settings = json.loads(descriptor.read_text())
    original = root / (name + ".jsonl")
    if digest(original) != settings["first_pass_sha256"]:
        raise ValueError("First-pass outcomes changed after retry selection.")
    retry_path = root / (name + "-operational-retry.jsonl")
    recovered = {}
    for row in rows(retry_path):
        if row["tic"] in recovered:
            raise ValueError("Duplicate retry outcome.")
        recovered[row["tic"]] = row
    if set(recovered) != set(settings["retry_hosts"]):
        raise ValueError("Wait for every selected retry outcome.")
    output = root / (output_name + ".jsonl")
    if output.exists():
        raise ValueError("Effective dataset already exists; inspect it rather than overwrite.")
    counts = Counter()
    temporary = output.with_name("." + output.name + ".building")
    with temporary.open("w") as stream:
        for row in rows(original):
            counts["first_pass_" + row["state"]] += 1
            after = recovered.get(row["tic"], row)
            if row["tic"] in recovered:
                if row["state"] != "failed" or not retryable(row.get("error", ""), root):
                    raise ValueError("Retry would replace an ineligible scientific outcome.")
                counts["retry_" + after["state"]] += 1
            counts["effective_" + after["state"]] += 1
            stream.write(json.dumps(after, allow_nan=False) + "\n")
    temporary.replace(output)
    write(root / (output_name + "-hosts.json"), cohort(root, name))
    original_settings = root / (name + "-settings.json")
    combined = json.loads(original_settings.read_text())
    combined["operational_recovery"] = {"policy": SELECTION, "builder_sha256": digest(Path(__file__)),
        "first_pass": name, "first_pass_sha256": digest(original), "first_pass_settings_sha256": digest(original_settings),
        "retry_sha256": digest(retry_path), "retry_settings_sha256": digest(descriptor), "counts": dict(counts),
        "interpretation": "One retry selected by network/cache failure only. Every original host retained. First-pass outcomes remain immutable and must be reported separately."}
    write(root / (output_name + "-settings.json"), combined)
    print(json.dumps(combined["operational_recovery"], indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    retry = sub.add_parser("run")
    retry.add_argument("--root", type=Path, required=True)
    retry.add_argument("--name", required=True)
    retry.add_argument("--source", type=Path, required=True)
    retry.add_argument("--catalog-harness", type=Path, required=True)
    retry.add_argument("--ses-accelerator", type=Path, required=True)
    retry.add_argument("--reuse", type=Path, default=Path(__file__).with_name("resume-discovery-benchmark.py"))
    retry.add_argument("--workers", type=int, default=1)
    effective = sub.add_parser("materialize")
    effective.add_argument("--root", type=Path, required=True)
    effective.add_argument("--name", required=True)
    effective.add_argument("--output-name", required=True)
    args = parser.parse_args()
    names = [args.name] + ([args.output_name] if args.action == "materialize" else [])
    if any(not name.replace("-", "").isalnum() for name in names):
        parser.error("Use simple experiment names.")
    import fcntl
    lock = (args.root / (args.name + "-operational-retry.lock")).open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        parser.error("An operational retry/materialization process is already active.")
    if args.action == "materialize":
        return materialize(args.root, args.name, args.output_name)
    if not 1 <= args.workers <= 8:
        parser.error("Use 1–8 workers.")
    settings = json.loads((args.root / (args.name + "-settings.json")).read_text())
    sources = {p.name: digest(p) for p in sorted((args.source / "services/worker/app/discovery").glob("*.py"))}
    if sources != settings["source_files"]:
        parser.error("Original scientific source changed.")
    if digest(args.catalog_harness) != settings.get("catalog_harness_sha256", settings.get("harness_sha256")):
        parser.error("Original search/scoring harness changed.")
    hosts = select(args.root, args.name, cohort(args.root, args.name))
    execution = {"retry_policy": SELECTION, "runner_sha256": digest(Path(__file__)),
                 "wrapper_sha256": digest(args.reuse), "original_harness_sha256": digest(args.catalog_harness),
                 "ses_accelerator_sha256": digest(args.ses_accelerator), "optional_search_cache": "disabled; unchanged numerical function",
                 "ses_execution": "native frozen source" if "leo_ses.py" in sources else "upstream-guarded window reuse"}
    descriptor = {"policy": SELECTION, "first_pass_sha256": digest(args.root / (args.name + ".jsonl")),
        "settings_sha256": digest(args.root / (args.name + "-settings.json")), "execution": execution,
        "retry_hosts": sorted(h["tic"] for h in hosts), "selection": "Only state/error used, across all declared partitions. Scientific labels, recoveries and flags are never selection criteria."}
    path = args.root / (args.name + "-operational-retry-settings.json")
    if path.exists() and json.loads(path.read_text()) != descriptor:
        parser.error("Existing retry descriptor changed.")
    write(path, descriptor)
    output = args.root / (args.name + "-operational-retry.jsonl")
    done = set()
    for row in rows(output) if output.exists() else []:
        if row["tic"] in done:
            parser.error("Duplicate retry outcome.")
        done.add(row["tic"])
    if not done <= set(descriptor["retry_hosts"]):
        parser.error("Undeclared retry outcome.")
    config = {"root": str(args.root), "name": args.name, "source": str(args.source), "harness": str(args.catalog_harness),
              "accelerator": str(args.ses_accelerator), "reuse": str(args.reuse), "execution": execution,
              "native_ses": "leo_ses.py" in sources}
    print(f"Selected {len(hosts)} operational retries; preserving {len(done)} completed retry outcomes.", flush=True)
    with multiprocessing.get_context("spawn").Pool(processes=args.workers, initializer=initialize,
            initargs=(config,), maxtasksperchild=8) as pool, output.open("a") as stream:
        for row in pool.imap_unordered(partial(run, root=args.root), [h for h in hosts if h["tic"] not in done], chunksize=1):
            stream.write(json.dumps(row, allow_nan=False) + "\n")
            stream.flush()
            print(row["tic"], row["state"], flush=True)


if __name__ == "__main__":
    main()
