#!/usr/bin/env python3
"""Offline covariance-aware search and coherent flux diagnostics.

Labels are joined only after search. Five-minute weighted-compressed SPOC photons;
not source attribution, a calibrated field FAP, or a planet probability.
"""

import os

os.environ.update(
    OPENBLAS_NUM_THREADS="1",
    OMP_NUM_THREADS="1",
    MKL_NUM_THREADS="1",
    NUMEXPR_NUM_THREADS="1",
    MPLBACKEND="Agg",
)
import pathlib
import sys
import json
import time
import hashlib
import multiprocessing
import resource
import traceback
import argparse
import importlib.util
import importlib.metadata
import platform
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services/worker"))
spec = importlib.util.spec_from_file_location(
    "gls_quality", ROOT / "scripts/benchmark-discovery-quality.py"
)
Q = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = Q
spec.loader.exec_module(Q)
from app.discovery import science, reports  # noqa: E402
from app.discovery.covariance.search import search, policy  # noqa: E402

G = {}


def validate_manifest(manifest):
    if manifest["search"] != Q.SEARCH:
        raise ValueError(
            "This frozen experiment requires blind 0.5–15 day reference options"
        )
    if any(i["product"]["provenance_name"] != "SPOC" for i in manifest["inputs"]):
        raise ValueError(
            "This experiment is qualified for the declared SPOC extraction"
        )


def measured_star(item):
    keys = (
        "teff",
        "logg",
        "metallicity",
        "mass",
        "radius",
        "mass_error",
        "radius_error",
    )
    return {key: item["star"][key] for key in keys if key in item["star"]}


def environment():
    packages = {}
    for name in (
        "numpy",
        "scipy",
        "astropy",
        "numba",
        "celerite2",
        "batman-package",
        "leo-vetter",
    ):
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = "not-installed"
    return {
        "python": sys.version,
        "architecture": platform.machine(),
        "packages": packages,
        "configured_BLAS_OMP_threads": 1,
    }


def code_hashes():
    paths = [
        pathlib.Path(__file__),
        pathlib.Path(Q.__file__),
        pathlib.Path(Q.PAIRED.__file__),
        *sorted((ROOT / "services/worker/app/discovery/covariance").glob("*.py")),
    ]
    return {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in paths}


def digest(b):
    return hashlib.sha256(b).hexdigest()


def save(p, d):
    p = pathlib.Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(reports.json_numbers(d), indent=2, allow_nan=False))


def bin_photons(curve):
    t, y, e = curve["time"], curve["flux"], curve["error"]
    good = np.isfinite(t) & np.isfinite(y) & np.isfinite(e) & (e > 0)
    t, y, e = t[good], y[good], e[good]
    order = np.argsort(t, kind="stable")
    t, y, e = t[order], y[order], e[order]
    origin = float(t.min())
    groups = np.floor((t - origin) / (5 / 1440)).astype(int)
    _, inverse = np.unique(groups, return_inverse=True)
    weight = 1 / e**2
    sw = np.bincount(inverse, weights=weight)
    return (
        np.bincount(inverse, weights=t * weight) / sw,
        np.bincount(inverse, weights=y * weight) / sw,
        np.sqrt(1 / sw),
    )


def init(manifest, output):
    os.environ["EXOPLANET_WORLD_WORK_ROOT"] = str(pathlib.Path(output) / "runtime")
    G.update(
        inputs={i["id"]: i for i in manifest["inputs"]},
        search=manifest["search"],
        output=pathlib.Path(output),
        startup=time.process_time(),
    )


def run_case(case):
    item = G["inputs"][case["input_id"]]
    start = time.process_time()
    wall = time.monotonic()
    rec = {k: case[k] for k in ["id", "tic", "input_id", "partition", "kind", "seed"]}
    try:
        if item["state"] != "ready":
            raise ValueError(
                "Frozen archive input unavailable: " + item.get("reason", "unknown")
            )
        if digest(pathlib.Path(item["path"]).read_bytes()) != item["sha256"]:
            raise ValueError("Frozen input changed")
        curve = science.load_curve(
            pathlib.Path(item["path"]), item["product"], case["tic"]
        )
        coverage = curve["time"].copy()
        rec.update(
            input_sha256=item["sha256"],
            coverage_sha256=digest(coverage.astype("<f8").tobytes()),
            input_cadences=len(coverage),
        )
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
            curve = {**curve, **{k: curve[k][order] for k in ["flux", "raw", "error"]}}
        # Fix truth/coverage eligibility before the search, including if it later fails.
        truths = [truth] if truth else case.get("references", [])
        probes = [
            Q.PAIRED.grade_signal(
                {"period_days": ref["period_days"], "epoch_btjd": ref["epoch_btjd"]},
                ref,
                coverage,
            )
            for ref in truths
        ]
        rec.update(truths=truths, coverage=probes)
        # The search API receives only photons, measured stellar inputs and blind range.
        t, y, e = bin_photons(curve)
        result = search(t, y, e, measured_star(item), G["search"])
        rec.update(result)
        candidates = result["candidates"]
        for c in candidates:
            c["research_review"] = policy(c)
        scores = []
        for ref in truths:
            probe = Q.PAIRED.grade_signal(
                {"period_days": ref["period_days"], "epoch_btjd": ref["epoch_btjd"]},
                ref,
                coverage,
            )
            # Keep initial-search recall separate from fitted-ephemeris review; never mix diagnostics across hypotheses.
            grades = [Q.PAIRED.grade_signal(c, ref, coverage) for c in candidates]
            matched = [c for c, g in zip(candidates, grades) if g["strict_detection"]]
            aliases = [c for c, g in zip(candidates, grades) if g["alias"]]
            fit_matched = []
            fit_alias = []
            for c in candidates:
                a = c["joint_assessment"]
                if a.get("state") != "fit":
                    continue
                g = Q.PAIRED.grade_signal(a, ref, coverage)
                if g["strict_detection"]:
                    fit_matched.append(c)
                if g["alias"]:
                    fit_alias.append(c)
            scores.append(
                {
                    "truth": ref,
                    **probe,
                    "detected": bool(matched),
                    "fitted_detected": bool(fit_matched),
                    "review_alert": any(c["research_review"] for c in fit_matched),
                    "alias_review_alert": any(c["research_review"] for c in fit_alias),
                    "matched_ranks": [c["rank"] for c in matched],
                    "alias_ranks": [c["rank"] for c in aliases],
                    "review_matched_ranks": [c["rank"] for c in fit_matched],
                }
            )
        rec.update(
            state="complete",
            truths=truths,
            scores=scores,
            source_attribution="not_evaluated",
            planet_validation="not_evaluated",
        )
    except Exception as exc:
        rec.update(
            state="unavailable"
            if case["kind"] == "injection"
            and not rec.get("candidates")
            and ("Cannot construct" in str(exc) or "intersects" in str(exc))
            else "failed",
            error=type(exc).__name__ + ": " + str(exc),
            traceback=traceback.format_exc(),
        )
    rec.update(
        cpu_seconds=time.process_time() - start,
        wall_seconds=time.monotonic() - wall,
        startup_cpu_seconds=G.pop("startup", 0.0),
        peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if sys.platform == "darwin" else 1024),
    )
    return reports.json_numbers(rec)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=pathlib.Path, required=True)
    p.add_argument("--output", type=pathlib.Path, required=True)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--limit", type=int)
    p.add_argument("--resume", action="store_true")
    a = p.parse_args()
    manifest = json.loads(a.manifest.read_text())
    validate_manifest(manifest)
    cases = sorted(
        manifest["cases"], key=lambda c: digest(("gls-v4-order:" + c["id"]).encode())
    )
    if a.limit:
        cases = cases[: a.limit]
    sources = code_hashes()
    source_app = Q.PAIRED.source_hashes(ROOT)
    plan = {
        "manifest_sha256": digest(a.manifest.read_bytes()),
        "research_source_hashes": sources,
        "application_source_hashes": source_app,
        "case_ids": [c["id"] for c in cases],
        "workers": a.workers,
        "environment": environment(),
        "method": "rotation-GLS-v4",
        "scope": __doc__,
    }
    a.output.mkdir(parents=True, exist_ok=a.resume)
    planfile = a.output / "plan.json"
    if planfile.exists() and json.loads(planfile.read_text()) != plan:
        raise ValueError("Resume plan changed")
    save(planfile, plan)
    pending = [
        c for c in cases if not (a.output / "cases" / (c["id"] + ".json")).exists()
    ]
    start = time.monotonic()
    done = len(cases) - len(pending)
    print("Planned", len(cases), "pending", len(pending), flush=True)
    with multiprocessing.get_context("spawn").Pool(
        a.workers,
        initializer=init,
        initargs=(manifest, str(a.output)),
        maxtasksperchild=100,
    ) as pool:
        for rec in pool.imap_unordered(run_case, pending, chunksize=1):
            save(a.output / "cases" / (rec["id"] + ".json"), rec)
            done += 1
            if done % 5 == 0 or done == len(cases):
                print(
                    done,
                    "/",
                    len(cases),
                    round(time.monotonic() - start, 1),
                    "s",
                    rec["state"],
                    flush=True,
                )
    if sources != code_hashes() or source_app != Q.PAIRED.source_hashes(ROOT):
        raise ValueError("Source changed during experiment")
    records = [
        json.loads((a.output / "cases" / (c["id"] + ".json")).read_text())
        for c in cases
    ]
    save(
        a.output / "report.json",
        {
            **plan,
            "cases": records,
            "current_session_wall_seconds": time.monotonic() - start,
            "cpu_seconds": sum(r["cpu_seconds"] for r in records),
            "scientific_cpu_seconds": sum(
                r.get("scientific_cpu_seconds", 0) for r in records
            ),
        },
    )


if __name__ == "__main__":
    main()
