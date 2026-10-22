#!/usr/bin/env python3
"""Local, catalog-blinded recovery of real confirmed planets through the worker.

Run with the worker's dependencies installed. Scientific outputs stay below
--output, never in the application queue. No production account is contacted.
Expected ephemerides are read only by the grading process, not the search child.
This deliberately selected pilot is not a completeness/reliability measurement.
Exit 0 means the experiment completed, not that every planet was recovered.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "worker"))

# Fixed before looking at recovery outcomes: a deep transit, shallow transit,
# and three planets around one star. Earliest public SPOC sector for each.
CASES = [("231663901", 1), ("261136679", 1), ("259377017", 3)]
PERIOD_TOLERANCE = .001  # 0.1%; half/double aliases reported separately.
SEARCH = {"source": "auto", "period_min": .5, "period_max": 15,
          "trend_days": 2, "mask_known": False}


def write(path, value):
    from app.discovery.archive import atomic_json
    atomic_json(path, value)


def blinded_catalog(tic, sectors):
    return {"signals": [], "checks": [{"source": "LOCAL BLIND TEST ONLY",
            "status": "checked", "scope": "Catalog intentionally hidden; not an actual absence check"}],
            "benchmark_only": True, "exofop_url": f"https://exofop.ipac.caltech.edu/tess/target.php?id={tic}"}


def blinded_tce(tic, sectors):
    return [], {'source': 'LOCAL BLIND TEST ONLY (TCE)', 'status': 'checked',
                'scope': 'Catalog intentionally hidden; not an actual absence check'}


def finish_deferred_followup(output, tic):
    """Run the deferred scientific stage locally, without queue bookkeeping."""
    path = output / f'result-{tic}.json'
    if not path.exists():
        return
    result = json.loads(path.read_text())
    if result.get('followup', {}).get('status') != 'pending':
        return  # Older snapshots already execute follow-up inside process.main.
    from app.discovery.followup import check_other_sectors
    from app.discovery.joint import add_joint_report
    started = time.perf_counter()
    try:
        check_other_sectors(output, result)
        add_joint_report(output, result)
    except Exception as error:
        result['benchmark_followup_error'] = type(error).__name__ + ': ' + str(error)
        result.setdefault('followup', {}).update(status='unavailable', reason=str(error))
    result['benchmark_stages'] = {
        'additional_sector_and_joint': {'elapsed_seconds': time.perf_counter() - started,
                                        'status': result.get('followup', {}).get('status')},
        'source_attribution': 'not_evaluated',
        'queue_scheduling': 'not_evaluated',
    }
    write(path, result)


def run_case(output, tic, sector, seed, search=None):
    """Run initial screening and deferred scientific follow-up in local output."""
    import numpy as np
    from app.discovery import process, science
    output.mkdir(parents=True, exist_ok=False)
    request = {**(search or SEARCH), "targets": [tic], "sectors": [sector], "benchmark_only": True}
    write(output / "job.json", request)
    write(output / "benchmark.json", {"catalog_blinded": True, "shuffle_seed": seed,
          "shuffle": "Joint permutation of raw/corrected flux and errors, keeping timestamps" if seed is not None else None})
    original_load = science.load_curve

    def load(*args, **kwargs):
        curve = original_load(*args, **kwargs)
        # Eligibility is measured before detrending, clipping, injection or any
        # trial-specific exclusion. A changed search must not change its own
        # denominator by discarding inconvenient reference events.
        coverage = output / f"coverage-{tic}-{curve['metadata']['sector']}.npz"
        if curve['metadata']['sector'] in request['sectors'] and not coverage.exists():
            np.savez_compressed(coverage, time_btjd=curve['time'])
        if seed is not None:
            order = np.random.default_rng(seed).permutation(len(curve["time"]))
            for key in ("raw", "flux", "error"):
                curve[key] = curve[key][order]
            curve["metadata"]["benchmark_shuffle_seed"] = seed
        return curve

    # No periods, epochs, durations, depths or planet names enter the child.
    # MAST selection, quality filtering, TIC stellar inputs, BLS, LEO reports,
    # follow-up eligibility and held-out-sector functions stay unchanged.
    # Source attribution and live queue scheduling are separate endpoints.
    with patch.object(process, "known_signals", blinded_catalog), patch.object(process, 'tce_signals', blinded_tce, create=True), patch.object(science, "load_curve", load):
        process.main(output)
        finish_deferred_followup(output, tic)


def grade_candidate(candidate, truth):
    period, expected = candidate["period_days"], truth["pl_orbper"]
    ratio = period / expected
    exact = abs(ratio - 1) <= PERIOD_TOLERANCE
    alias = next((h for h in (.5, 2.) if abs(ratio / h - 1) <= PERIOD_TOLERANCE), None)
    epoch = truth.get("pl_tranmid")
    duration = truth.get("pl_trandur")
    offset = abs((candidate["epoch_bjd_tdb"] - epoch + expected / 2) % expected - expected / 2) if epoch else None
    # A historical published ephemeris may drift; show the residual, not just a
    # generous period-only success. Allow one published transit duration.
    phase_ok = offset is not None and duration is not None and offset <= duration / 24
    return {"period_recovered": exact, "alias": alias, "epoch_offset_hours": offset * 24 if offset is not None else None,
            "epoch_consistent": phase_ok, "recovered": exact and phase_ok,
            "period_relative_error": abs(ratio - 1)}


def summarize_case(directory, tic, truths):
    from app.discovery.survey import summarize, signal_group
    from app.discovery.catalog_policy import period_matches
    path = directory / f"result-{tic}.json"
    if not path.exists():
        return {"state": "failed", "directory": str(directory), "outcome": json.loads((directory / "outcome.json").read_text()) if (directory / "outcome.json").exists() else None}
    result = json.loads(path.read_text())
    signals = summarize({"results": [result]})
    groups = {s["rank"]: signal_group(s) for s in signals}
    candidates = [{"rank": c["rank"], "period_days": c["period_days"], "depth_ppm": c["depth_ppm"], "transits": c["transits"],
                   "snr": c["snr"], "group": groups[c["rank"]], "vetting": c.get("vetting", {}).get("status"),
                   "concerns": [v["test"] for v in c.get("vetting", {}).get("checks", []) if v["status"] == "concern"],
                   "incomplete": [v["test"] for v in c.get("vetting", {}).get("checks", []) if v["status"] == "not_evaluated"]}
                  for c in result["candidates"]]
    planets = []
    for truth in truths:
        scored = [(c, grade_candidate(c, truth)) for c in result["candidates"]]
        c, score = min(scored, key=lambda pair: (not pair[1]["recovered"], not pair[1]["period_recovered"], pair[1]["alias"] is None, pair[1]["period_relative_error"])) if scored else ({}, {"recovered": False})
        matched = score["recovered"] or (score.get("alias") is not None and score.get("epoch_consistent"))
        vet = c.get('vetting', {})
        planets.append({"name": truth["pl_name"], "expected_period_days": truth["pl_orbper"], **score,
                        "period_in_search_range": result["searched_period_days"][0] <= truth["pl_orbper"] <= result["searched_period_days"][1],
                        "rank": c.get("rank") if matched else None,
                        "detected_period_days": c.get("period_days") if matched else None,
                        "group": groups.get(c.get("rank")) if matched else None,
                        "endpoints": {"strict_detection": bool(score.get('recovered')),
                            "alias_detection": bool(score.get('alias') is not None and score.get('epoch_consistent')),
                            "retained": bool(matched and groups.get(c.get('rank')) in {'shortlist', 'incomplete'}),
                            "flux_passed": bool(matched and vet.get('status') == 'clear'),
                            "source_attribution": c.get('pixel_status', vet.get('pixel_status', 'not_evaluated')) if matched else 'not_detected',
                            "novelty": 'not_evaluated_catalog_blinded',
                            "planet_validation": vet.get('validation_status', 'not_evaluated') if matched else 'not_detected'}})
    unblinded = deepcopy(result)
    catalog = [{"name": p["pl_name"], "period": p["pl_orbper"], "epoch": p.get("pl_tranmid"),
                "duration_hours": p.get("pl_trandur"),
                "source": "Confirmed" if p.get('label', 'confirmed') == 'confirmed' else 'TOI',
                "disposition": {'confirmed': 'CP', 'false-positive': 'FP', 'false-alarm': 'FA'}.get(p.get('label', 'confirmed'), 'Unresolved')}
               for p in truths]
    import numpy as np
    coverage = []
    for source in directory.glob(f"coverage-{tic}-*.npz"):
        with np.load(source, allow_pickle=False) as data:
            coverage.extend(data['time_btjd'] + 2457000)
    for c in unblinded["candidates"]:
        c["matches"] = period_matches(c["period_days"], catalog, epoch_bjd=c.get('epoch_bjd_tdb'),
            duration_days=c.get('duration_hours', 0) / 24, observed_times=coverage,
            period_error_days=c.get('period_error_days'), epoch_error_days=c.get('epoch_error_days'))
    restored = [{"rank": s["rank"], "group": signal_group(s)} for s in summarize({"results": [unblinded]})]
    followup = result.get("followup", {})
    joint = [{"rank": s["rank"], "status": s["status"], "period_days": s.get("best", {}).get("period_days"),
              "sector_depth_snr": s.get("best", {}).get("sector_depth_snr")}
             for s in followup.get("joint", {}).get("signals", [])]
    return {"state": "complete", "directory": str(directory), "cadences": result["cadences"], "searched_period_days": result["searched_period_days"],
            "planets": planets, "candidates": candidates, "groups_with_catalog_restored": restored,
            "followup": {"status": followup.get("status"), "sectors": [s["sector"] for s in followup.get("sectors", [])], "errors": followup.get("errors", []), "joint": joint},
            "benchmark_stages": result.get('benchmark_stages'),
            "products": result["products"], "software": result.get("software"), "report_error": result.get("report_error")}


def fetch_truth(output):
    import requests
    query = ("select pl_name,tic_id,pl_orbper,pl_tranmid,pl_trandur,pl_trandep,pl_rade "
             "from pscomppars where tran_flag=1 and tic_id in (" + ",".join(f"'TIC {tic}'" for tic, _ in CASES) + ") order by tic_id,pl_orbper")
    response = requests.get("https://exoplanetarchive.ipac.caltech.edu/TAP/sync", params={"query": query, "format": "json"}, timeout=60)
    response.raise_for_status()
    payload = {"url": response.url, "retrieved_at": datetime.now(timezone.utc).isoformat(), "sha256": hashlib.sha256(response.content).hexdigest(), "rows": response.json()}
    if len(payload["rows"]) != 5:
        raise ValueError("Expected five confirmed transiting reference planets; inspect the truth query before proceeding")
    write(output / "truth.json", payload)
    return payload["rows"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--controls", type=int, default=1, choices=range(0, 6), help="Shuffled realizations per star; not a false-alarm calibration")
    parser.add_argument("--timeout", type=int, default=1200)
    parser.add_argument("--summarize", action="store_true", help="Regrade retained results without rerunning detection")
    parser.add_argument("--case", nargs=2, metavar=("TIC", "SECTOR"), help=argparse.SUPPRESS)
    parser.add_argument("--seed", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--trend-days", type=float, help=argparse.SUPPRESS)
    args = parser.parse_args()
    output = args.output.resolve()
    if args.case:
        if args.trend_days is not None and not .25 <= args.trend_days <= 10:
            parser.error("Detrending window must be between 0.25 and 10 days")
        run_case(output, args.case[0], int(args.case[1]), args.seed,
                 {**SEARCH, "trend_days": args.trend_days} if args.trend_days is not None else None)
        return
    if args.trend_days is not None:
        parser.error("Use benchmark-discovery-corpus.py for controlled configuration comparisons")
    if args.summarize:
        report = json.loads((output / "report.json").read_text())
        truths = json.loads((output / "truth.json").read_text())["rows"]
        for case in report["cases"]:
            expected = [t for t in truths if t["tic_id"] == f"TIC {case['tic']}"] if case["shuffle_seed"] is None else []
            case.update(summarize_case(Path(case["directory"]), case["tic"], expected))
        report["scorer_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        write(output / "report.json", report)
        return
    output.mkdir(parents=True, exist_ok=False)
    (output / "benchmark-source.py").write_bytes(Path(__file__).read_bytes())
    truths = fetch_truth(output)
    report = {"benchmark_only": True, "created_at": datetime.now(timezone.utc).isoformat(), "search": SEARCH,
              "benchmark_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "cases_preselected": CASES, "period_tolerance": PERIOD_TOLERANCE, "epoch_tolerance": "One published transit duration",
              "limitations": ["Selected positive controls, not a representative completeness sample", "Shuffling destroys time correlation; not a real false-positive-rate estimate", "Catalog availability and sky-wide target enumeration are not tested", "Flux vetting and held-out measurements do not validate a planet"], "cases": []}
    env = {**os.environ, "EXOPLANET_WORLD_WORK_ROOT": str(output / "work"), "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1", "MPLBACKEND": "Agg"}
    for tic, sector in CASES:
        for index in range(args.controls + 1):
            seed = None if index == 0 else 20261022 + index
            directory = output / f"tic-{tic}-s{sector}" / ("real" if seed is None else f"shuffle-{seed}")
            directory.parent.mkdir(parents=True, exist_ok=True)
            print(f"TIC {tic} sector {sector}: {'real light curve' if seed is None else 'shuffled control'}", flush=True)
            command = [sys.executable, __file__, "--output", str(directory), "--case", tic, str(sector)]
            if seed is not None:
                command += ["--seed", str(seed)]
            started = time.monotonic()
            with (directory.parent / f"{directory.name}.log").open("w") as log:
                try:
                    child = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout)
                    exit_code = child.returncode
                except subprocess.TimeoutExpired:
                    exit_code = "timeout"
            expected = [t for t in truths if t["tic_id"] == f"TIC {tic}"] if seed is None else []
            summary = summarize_case(directory, tic, expected)
            summary.update(tic=tic, sector=sector, shuffle_seed=seed, elapsed_seconds=round(time.monotonic() - started, 2), exit_code=exit_code)
            report["cases"].append(summary)
            write(output / "report.json", report)
            print(json.dumps({k: summary.get(k) for k in ("state", "elapsed_seconds", "planets", "candidates", "followup")}), flush=True)
    print(f"Evidence: {output / 'report.json'}", flush=True)
    if any(c["state"] != "complete" or c["exit_code"] != 0 for c in report["cases"]):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
