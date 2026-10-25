#!/usr/bin/env python3
"""Compare an archived research branch full pipeline on the frozen quality corpus.

Run with that branch's dependencies installed. Scientific labels enter only the
post-search scorer; public FITS hashes and decoded cadence identities are pinned.
The full branch pipeline includes all default preservation profiles, original and
fitted native flux checks. RAVEN, TLS and additional views are separate endpoints."""

import os

os.environ.update(
    OPENBLAS_NUM_THREADS="1",
    OMP_NUM_THREADS="1",
    MKL_NUM_THREADS="1",
    NUMEXPR_NUM_THREADS="1",
    MPLBACKEND="Agg",
)
import argparse
import importlib.util
import json
import multiprocessing
import pathlib
import resource
import shutil
import sys
import time
import traceback

REPO = pathlib.Path(__file__).resolve().parent.parent


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


Q = module("quality_compare", REPO / "scripts/benchmark-discovery-quality.py")
G = {}


def blind_manifest(case, item, photons, search):
    """Build an explicit allowlist; catalogue labels and timing never enter search."""
    if (
        set(search) != {"period_min", "period_max", "trend_days", "mask_known"}
        or search["mask_known"]
    ):
        raise ValueError(
            "The comparison requires blind search options without catalogue masks"
        )
    if item["product"]["provenance_name"] != "SPOC":
        raise ValueError("This comparison requires the declared SPOC extraction")
    return {
        "tic": case["tic"],
        "partition": case["partition"],
        "options": dict(search),
        "reference_extraction": "SPOC",
        "reference_sectors": [item["sector"]],
        "extractions": [{"name": "SPOC", "prepared": str(photons)}],
        "scope": "Same public SPOC photons; default preservation profiles, original and fitted native flux checks",
        "star": dict(item["star"]),
        "stellar_source": item["stellar_source"],
    }


def method_hypotheses(method):
    """Retain each original/fitted assessment whole, without merging checks."""
    result = method.get("result") or {}
    originals = result.get("candidates", [])
    output = [
        {**c, "method": method["profile"], "original_rank": c["rank"]}
        for c in originals
    ]
    by_rank = {c["rank"]: c for c in originals}
    for fit in result.get("fitted_flux_vetting", []):
        if fit["state"] == "evaluated":
            output.append(
                {
                    **by_rank[fit["original_rank"]],
                    **fit["fitted_ephemeris"],
                    "vetting": fit["vetting"],
                    "method": method["profile"] + "-fitted",
                    "original_rank": fit["original_rank"],
                }
            )
    return output


def init(manifest, output, source):
    sys.path.insert(0, str(source / "services/worker"))
    sys.path.insert(0, str(source / "scripts"))
    os.environ["EXOPLANET_WORLD_WORK_ROOT"] = str(output / "runtime")
    G.update(
        manifest=manifest,
        inputs={i["id"]: i for i in manifest["inputs"]},
        output=output,
        source=source,
        startup=time.process_time(),
    )
    G["runner"] = module("remote_runner", source / "scripts/run-discovery-pipeline.py")


def run(case):
    import numpy as np
    from app.discovery import science, reports, screening_policy

    item = G["inputs"][case["input_id"]]
    folder = G["output"] / "methods" / case["id"]
    folder.mkdir(parents=True)
    start, cpu = time.monotonic(), time.process_time()
    record = {
        k: case[k] for k in ("id", "tic", "input_id", "partition", "kind", "seed")
    }
    try:
        if Q.digest(pathlib.Path(item["path"]).read_bytes()) != item["sha256"]:
            raise ValueError("Frozen FITS changed")
        curve = science.load_curve(
            pathlib.Path(item["path"]), item["product"], case["tic"]
        )
        coverage = curve["time"].copy()
        truth = None
        if case["kind"] == "injection":
            curve, truth = Q.inject(curve, item, case)
        elif case["kind"] == "inverted":
            curve = {**curve, "flux": 2 - curve["flux"], "raw": 2 - curve["raw"]}
        elif case["kind"] == "block-permuted":
            blocks = np.floor((coverage - coverage.min()) / 0.5).astype(int)
            groups = [np.flatnonzero(blocks == b) for b in np.unique(blocks)]
            order = np.concatenate(
                [
                    groups[i]
                    for i in np.random.default_rng(case["seed"]).permutation(
                        len(groups)
                    )
                ]
            )
            curve = {**curve, **{k: curve[k][order] for k in ("flux", "raw", "error")}}
        photons = folder / "photons"
        photons.mkdir()
        arr = photons / "input-curves.npz"
        np.savez_compressed(
            arr,
            columns=["time_btjd", "raw_flux", "corrected_flux", "flux_error", "sector"],
            rows=np.column_stack(
                [curve[k] for k in ("time", "raw", "flux", "error", "sector")]
            ),
        )
        Q.save(
            photons / "input-curves.json",
            {
                "tic": case["tic"],
                "partition": case["partition"],
                "state": "prepared",
                "arrays_sha256": Q.digest(arr.read_bytes()),
                "inputs": [{"metadata": curve["metadata"]}],
            },
        )
        blind = blind_manifest(case, item, photons, G["manifest"]["search"])
        Q.save(folder / "blind-manifest.json", blind)
        scientific_cpu = time.process_time()
        scientific_wall = time.monotonic()
        with (folder / "pipeline.log").open("w") as log:
            import contextlib

            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                G["runner"].run(
                    folder / "blind-manifest.json",
                    G["source"],
                    folder / "pipeline",
                    refine=True,
                    vet=True,
                    vet_fits=True,
                    weak_short_circuit=True,
                    execution_order="round-robin",
                )
        record.update(
            pipeline_cpu_seconds=time.process_time() - scientific_cpu,
            pipeline_wall_seconds=time.monotonic() - scientific_wall,
        )
        candidates = []
        methods = []
        for path in sorted((folder / "pipeline/methods").glob("*.json")):
            method = json.loads(path.read_text())
            result = method.get("result")
            methods.append(
                {
                    k: method.get(k)
                    for k in ("extraction", "group", "profile", "state", "reason")
                }
            )
            if not result:
                continue
            candidates.extend(method_hypotheses(method))
        for i, c in enumerate(candidates, 1):
            c["rank"] = i
            c["remote_screening_without_model"] = screening_policy.decide(
                c.get("vetting", {}), {"state": "unsupported"}
            )
        truths = [truth] if truth else case.get("references", [])
        probes = [
            Q.PAIRED.grade_signal(
                {"period_days": t["period_days"], "epoch_btjd": t["epoch_btjd"]},
                t,
                coverage,
            )
            for t in truths
        ]
        scores = []
        for t, probe in zip(truths, probes):
            grades = [Q.PAIRED.grade_signal(c, t, coverage) for c in candidates]
            matched = [c for c, g in zip(candidates, grades) if g["strict_detection"]]
            alias = [c for c, g in zip(candidates, grades) if g["alias"]]
            scores.append(
                {
                    "truth": t,
                    **probe,
                    "detected": bool(matched),
                    "review_alert": any(Q.review(c) for c in matched),
                    "flux_clear": any(
                        c.get("vetting", {}).get("status") == "clear" for c in matched
                    ),
                    "alias_review_alert": any(Q.review(c) for c in alias),
                    "matched_ranks": [c["rank"] for c in matched],
                    "alias_ranks": [c["rank"] for c in alias],
                    "remote_review_alert_without_model": any(
                        c["remote_screening_without_model"]["review_alert"]
                        for c in matched
                    ),
                    "remote_alias_review_alert_without_model": any(
                        c["remote_screening_without_model"]["review_alert"]
                        for c in alias
                    ),
                }
            )
        record.update(
            state="complete",
            method_failures=sum(m["state"] == "failed" for m in methods),
            scientific_coverage="partial"
            if any(m["state"] == "failed" for m in methods)
            else "complete",
            candidates=candidates,
            scores=scores,
            truths=truths,
            coverage=probes,
            methods=methods,
            input_sha256=item["sha256"],
            input_cadences=len(coverage),
            coverage_sha256=Q.digest(coverage.astype("<f8").tobytes()),
            model_assessment="not_evaluated",
            source_attribution="not_evaluated",
            planet_validation="not_evaluated",
        )
    except Exception as e:
        record.update(state="failed", error=repr(e), traceback=traceback.format_exc())
    finally:
        shutil.rmtree(folder / "photons", ignore_errors=True)
    record.update(
        cpu_seconds=time.process_time() - cpu,
        wall_seconds=time.monotonic() - start,
        startup_cpu_seconds=G.pop("startup", 0.0),
        peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )
    return reports.json_numbers(record)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=pathlib.Path, required=True)
    p.add_argument("--output", type=pathlib.Path, required=True)
    p.add_argument("--source", type=pathlib.Path, required=True)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--partition", default="development")
    a = p.parse_args()
    m = json.loads(a.manifest.read_text())
    cs = sorted(
        [c for c in m["cases"] if c["partition"] == a.partition],
        key=lambda c: Q.digest(("remote-order:" + c["id"]).encode()),
    )
    cs = cs[: a.limit] if a.limit else cs
    a.output.mkdir(parents=True, exist_ok=False)
    hashes = Q.PAIRED.source_hashes(a.source)
    Q.save(
        a.output / "plan.json",
        {
            "manifest_sha256": Q.digest(a.manifest.read_bytes()),
            "source_sha256": hashes,
            "adapter_sha256": Q.digest(pathlib.Path(__file__).read_bytes()),
            "quality_harness_sha256": Q.digest(pathlib.Path(Q.__file__).read_bytes()),
            "scorer_sha256": Q.digest(pathlib.Path(Q.PAIRED.__file__).read_bytes()),
            "pipeline_runner_sha256": Q.digest(
                (a.source / "scripts/run-discovery-pipeline.py").read_bytes()
            ),
            "cases": cs,
            "workers": a.workers,
            "endpoint": "Native flux and independent remote policy without RAVEN; all default nine preservation profiles plus reference; same single sector inputs; no TLS/additional views",
        },
    )
    records = []
    start = time.monotonic()
    with multiprocessing.get_context("spawn").Pool(
        a.workers, initializer=init, initargs=(m, a.output, a.source)
    ) as pool:
        for r in pool.imap_unordered(run, cs):
            records.append(r)
            Q.save(a.output / "cases" / (r["id"] + ".json"), r)
            print(
                len(records),
                "/",
                len(cs),
                r["id"],
                r["state"],
                round(r["cpu_seconds"], 2),
                "CPU s",
                flush=True,
            )
    if hashes != Q.PAIRED.source_hashes(a.source):
        raise ValueError("Source changed")
    Q.save(
        a.output / "report.json",
        {
            "cases": records,
            "elapsed_seconds": time.monotonic() - start,
            "cpu_seconds": sum(r["cpu_seconds"] for r in records),
            "summary": Q.summarize(records),
        },
    )


if __name__ == "__main__":
    main()
