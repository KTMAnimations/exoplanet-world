#!/usr/bin/env python3
"""Offline, host-separated study of review priority after blind transit search.

This never changes photometry, transit detections, LEO metrics or LEO verdicts.
It studies a separate human-review decision, with development-only model fitting,
tuning-only thresholds, and an immutable descriptor required for sealed testing.
Unreported background stars measure review workload, not a false-positive rate.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import re

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit

VERSION = "leo-review-priority-study-1"
TESTS = ["weak", "invalid_transits", "bad_shape", "non_unique", "chases", "dmm", "single_event",
         "bad_fit", "sinusoidal", "unphysical_duration", "asymmetric", "chi", "data_gapped",
         "odd_even", "vshaped", "large", "secondary"]
FEATURES = ["log_MES", "log_new_MES", "log_CHI", "log_N_transit", "retained_event_fraction",
            "mean_chases", "DMM", "SHP", "Fred", "single_event_fraction", "log_Rp", "transit_b",
            "transit_RpRs", "secondary_depth_fraction", "secondary_margin", "log_period",
            "log_depth", "odd_even_sigma"] + ["concern_" + t for t in TESTS] + ["missing_check_" + t for t in TESTS]
REGULARIZATION = .03
BACKGROUND_ADDITIONAL_FRACTION = .002
SPLIT = re.compile(rb'"partition"\s*:\s*"([^"\s]+)"')
TIC = re.compile(rb'"tic"\s*:\s*"(\d+)"')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else np.nan


def features(candidate):
    metrics = candidate.get("vetting", {}).get("metrics", {})
    v = lambda k: number(metrics.get(k))
    def log(k):
        x = v(k)
        return math.log(x) if x > 0 else np.nan
    def ratio(a, b):
        return v(a) / v(b) if v(b) > 0 else np.nan
    odd_even = [v(k) for k in ("sig_dep", "transit_sig_dep", "trap_sig_dep")]
    values = [log("MES"), log("new_MES"), log("CHI"), log("N_transit"), ratio("new_N_transit", "N_transit"),
              v("mean_chases"), v("DMM"), v("SHP"), v("Fred"), ratio("max_SES", "MES"), log("Rp"),
              v("transit_b"), v("transit_RpRs"), ratio("dep_sec", "dep"), ratio("sig_sec", "Fred") - v("FA1"),
              log("per"), log("dep"), max((x for x in odd_even if np.isfinite(x)), default=np.nan)]
    checks = {c["test"]: c.get("status") for c in candidate.get("vetting", {}).get("checks", [])}
    values += [float(checks.get(t) == "concern") for t in TESTS]
    values += [float(checks.get(t) not in {"clear", "concern"}) for t in TESTS]
    return np.asarray(values, dtype=float)


def eligible(candidate):
    vet = candidate.get("vetting", {})
    checks, metrics, thresholds = vet.get("checks", []), vet.get("metrics", {}), vet.get("thresholds", {})
    if len(checks) != len(TESTS) or {c.get("test") for c in checks} != set(TESTS):
        return False
    strength = number(thresholds.get("MES"))
    return bool(strength > 0 and number(metrics.get("MES")) >= strength
                and number(metrics.get("new_MES")) >= strength and number(metrics.get("new_N_transit")) >= 2)


def baseline(candidate):
    return candidate.get("vetting", {}).get("status") in {"clear", "not_evaluated"}


def read_rows(path, partition, snapshot=None):
    """Do not deserialize another partition's scientific outcomes."""
    if partition not in {"development", "tuning", "sealed-test"}:
        raise ValueError("Choose one declared host partition.")
    digest, used, seen = hashlib.sha256(), 0, set()
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                break
            if snapshot and used + len(line) > snapshot["bytes"]:
                break
            used += len(line)
            digest.update(line)
            split = SPLIT.search(line[:300])
            identity = TIC.search(line[:300])
            if not split or not identity:
                raise ValueError("Missing declared host/partition prefix.")
            tic = identity.group(1).decode()
            if tic in seen:
                raise ValueError("Duplicate host in one experiment.")
            seen.add(tic)
            if split.group(1).decode() == partition:
                yield json.loads(line)
    if snapshot and (used != snapshot["bytes"] or digest.hexdigest() != snapshot["sha256"]):
        raise ValueError("Frozen experiment inputs changed.")


def snapshot(path):
    digest, used, hosts = hashlib.sha256(), 0, set()
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                break
            identity = TIC.search(line[:300])
            if not identity or identity.group(1) in hosts:
                raise ValueError("Missing/duplicate host in experiment.")
            hosts.add(identity.group(1))
            used += len(line)
            digest.update(line)
    return {"bytes": used, "sha256": digest.hexdigest(), "hosts": len(hosts)}


def labelled(rows):
    result, ambiguous = [], 0
    for row in rows:
        scores = {s["toi"]: s for s in row.get("scores", [])}
        labels = defaultdict(set)
        for truth in row.get("references", []):
            disposition = truth.get("tfopwg_disp")
            if disposition not in {"CP", "KP", "FP", "FA", "EB"}:
                continue
            score = scores.get(truth["toi"], {})
            for rank in set(score.get("matched_ranks", []) + score.get("aliases", [])):
                labels[rank].add(int(disposition in {"CP", "KP"}))
        for candidate in row.get("candidates", []):
            label = labels.get(candidate["rank"], set())
            if len(label) > 1:
                ambiguous += 1
            elif label:
                result.append({"tic": row["tic"], "label": next(iter(label)), "candidate": candidate,
                               "negative_kind": "EB" if any(t.get("tfopwg_disp") == "EB" for t in row.get("references", [])) else "TOI-FP-FA"})
    return result, ambiguous


def transform(x, model):
    x = np.asarray(x, dtype=float).reshape((-1, len(FEATURES)))
    missing = ~np.isfinite(x)
    filled = np.where(missing, np.asarray(model["median"]), x)
    standardized = np.clip((filled - model["median"]) / model["scale"], -10, 10)
    return np.column_stack((np.ones(len(x)), standardized, missing))


def fit(examples):
    if {r["label"] for r in examples} != {0, 1}:
        raise ValueError("Training needs independently labelled examples of both classes.")
    x = np.asarray([features(r["candidate"]) for r in examples])
    y = np.asarray([r["label"] for r in examples])
    median = np.asarray([np.median(c[np.isfinite(c)]) if np.any(np.isfinite(c)) else 0. for c in x.T])
    filled = np.where(np.isfinite(x), x, median)
    scale = np.std(filled, axis=0)
    model = {"features": FEATURES, "median": median.tolist(), "scale": np.where(scale > 1e-6, scale, 1.).tolist(),
             "regularization": REGULARIZATION, "score_meaning": "Uncalibrated review-priority logit; not a planet probability."}
    z = transform(x, model)
    counts = Counter((r["tic"], r["label"]) for r in examples)
    weights = np.asarray([1 / counts[r["tic"], r["label"]] for r in examples])
    weights[y == 1] *= .5 / np.sum(weights[y == 1])
    negative_kinds = {r.get("negative_kind", "TOI-FP-FA") for r in examples if not r["label"]}
    for kind in sorted(negative_kinds):
        selected = np.asarray([not r["label"] and r.get("negative_kind", "TOI-FP-FA") == kind for r in examples])
        weights[selected] *= (.5 / len(negative_kinds)) / np.sum(weights[selected])
    model["training_weights"] = "Equal positive/negative weight; equal negative-catalog stratum weight; one unit per host/class before normalization."
    def objective(coefficients):
        logits = z @ coefficients
        gradient = z.T @ (weights * (expit(logits) - y))
        gradient[1:] += REGULARIZATION * coefficients[1:]
        value = np.sum(weights * (np.logaddexp(0, logits) - y * logits))
        value += REGULARIZATION * np.dot(coefficients[1:], coefficients[1:]) / 2
        return value, gradient
    result = minimize(objective, np.zeros(z.shape[1]), jac=True, method="L-BFGS-B", options={"maxiter": 500, "gtol": 1e-7})
    if not result.success:
        raise RuntimeError(result.message)
    model["coefficients"] = result.x.tolist()
    return model


def predict(candidate, model):
    if model.get("features") != FEATURES:
        raise ValueError("Model feature schema changed.")
    return float(transform(features(candidate)[None, :], model)[0] @ model["coefficients"])


def retained(candidate, model, policy, cached=None):
    before, allowed, value = cached if cached is not None else (baseline(candidate), eligible(candidate), None)
    if not policy.get("enabled") or not allowed:
        return before
    if value is None:
        value = predict(candidate, model)
    threshold = policy.get("demote_below") if before else policy.get("retain_at_least")
    return before if threshold is None else value >= threshold


def summarize(rows, backgrounds, model, policy, predictions=None):
    def decision(candidate):
        return retained(candidate, model, policy, predictions.get(id(candidate)) if predictions else None)
    groups = {k: {"all": [], "in_range_two_covered_events": []} for k in ("confirmed-known", "unconfirmed", "labelled-false-signals", "catalogued-eb-signals")}
    by_host = defaultdict(lambda: np.zeros(4))
    changes = []
    for row in rows:
        candidates = {c["rank"]: c for c in row.get("candidates", [])}
        scores = {s["toi"]: s for s in row.get("scores", [])}
        for truth in row.get("references", []):
            kind = {"CP": "confirmed-known", "KP": "confirmed-known", "PC": "unconfirmed", "APC": "unconfirmed",
                    "FP": "labelled-false-signals", "FA": "labelled-false-signals", "EB": "catalogued-eb-signals"}.get(truth.get("tfopwg_disp"))
            if not kind:
                continue
            score = scores.get(truth["toi"], {})
            exact = [candidates[r] for r in score.get("matched_ranks", []) if r in candidates]
            aliased = exact + [candidates[r] for r in score.get("aliases", []) if r in candidates]
            before = any(baseline(c) for c in exact)
            after = any(decision(c) for c in exact)
            before_alias = any(baseline(c) for c in aliased)
            after_alias = any(decision(c) for c in aliased)
            record = {"detected_exact": bool(exact), "detected_including_half_double": bool(aliased),
                      "baseline_review_exact": before, "proposed_review_exact": after,
                      "baseline_review_including_half_double": before_alias, "proposed_review_including_half_double": after_alias,
                      "raw_flux_clear_exact": any(c.get("vetting", {}).get("status") == "clear" for c in exact)}
            groups[kind]["all"].append(record)
            if score.get("scorable") and score.get("within_declared_search") and score.get("observable_periodic"):
                groups[kind]["in_range_two_covered_events"].append(record)
            if kind in {"confirmed-known", "labelled-false-signals", "catalogued-eb-signals"}:
                offset = 0 if kind == "confirmed-known" else 2
                by_host[row["tic"]][offset] += int(after) - int(before)
                by_host[row["tic"]][offset + 1] += int(after_alias) - int(before_alias)
                if before != after or before_alias != after_alias:
                    changes.append({"tic": row["tic"], "toi": truth["toi"], "disposition": truth.get("tfopwg_disp"), **record})
    output = {"states": dict(Counter(r["state"] for r in rows)), "processed_hosts": len(rows), "groups": {}, "changes": changes}
    for kind, scopes in groups.items():
        output["groups"][kind] = {scope: {"total_signals": len(values), **{k: sum(v[k] for v in values) for k in values[0]}}
                                  if values else {"total_signals": 0} for scope, values in scopes.items()}
    workload = Counter(processed_hosts=len(backgrounds), complete=sum(r["state"] == "complete" for r in backgrounds))
    for row in backgrounds:
        before = any(baseline(c) for c in row.get("candidates", []))
        after = any(decision(c) for c in row.get("candidates", []))
        workload.update(baseline_review_hosts=int(before), proposed_review_hosts=int(after),
                        added_review_hosts=int(after and not before), removed_review_hosts=int(before and not after))
    output["background_workload"] = {**{k: workload[k] for k in ["processed_hosts", "complete", "baseline_review_hosts",
        "proposed_review_hosts", "added_review_hosts", "removed_review_hosts"]},
        "interpretation": "TOI-unreported stars are not certified negatives; these counts measure review workload."}
    return output, by_host


def bootstrap_changes(hosts, draws=2000):
    """Paired bootstrap with the host, rather than each signal, as sampling unit."""
    values = np.asarray(list(hosts.values()))
    keys = ["confirmed_review_exact", "confirmed_review_including_half_double", "false_review_exact", "false_review_including_half_double"]
    if not len(values):
        return {k: None for k in keys}
    rng = np.random.default_rng(793204)
    samples = np.asarray([np.sum(values[rng.integers(0, len(values), len(values))], axis=0) for _ in range(draws)])
    intervals = np.percentile(samples, [2.5, 97.5], axis=0)
    return {k: {"change": float(np.sum(values[:, i])), "paired_host_bootstrap95": intervals[:, i].tolist()}
            for i, k in enumerate(keys)}


def tune(rows, backgrounds, model):
    examples, ambiguous = labelled(rows)
    predictions = {id(c): (baseline(c), eligible(c), predict(c, model))
                   for row in rows + backgrounds for c in row.get("candidates", [])}
    protected = set()
    for row in rows:
        scores = {s["toi"]: s for s in row.get("scores", [])}
        for truth in row.get("references", []):
            if truth.get("tfopwg_disp") not in {"CP", "KP", "PC", "APC"}:
                continue
            score = scores.get(truth["toi"], {})
            protected.update((row["tic"], rank) for rank in score.get("matched_ranks", []) + score.get("aliases", []))
    positive_baseline = [predict(c, model) for row in rows for c in row.get("candidates", [])
                         if (row["tic"], c["rank"]) in protected and baseline(c) and eligible(c)]
    # PC/APC are not training positives, but protect their existing tuning review
    # decisions too. Absence of confirmation is not a negative training label.
    low = min(positive_baseline) if positive_baseline else None
    negative_add = [predict(r["candidate"], model) for r in examples
                    if not r["label"] and not baseline(r["candidate"]) and eligible(r["candidate"])]
    lower_high = float(np.nextafter(max(negative_add), np.inf)) if negative_add else -np.inf
    highs = {predict(c, model) for row in rows + backgrounds for c in row.get("candidates", [])
             if not baseline(c) and eligible(c)}
    highs = [None] + sorted((v for v in highs if v >= lower_high), reverse=True)
    original, _ = summarize(rows, backgrounds, model, {"enabled": False}, predictions)
    allowed_background = math.floor(BACKGROUND_ADDITIONAL_FRACTION * len(backgrounds))
    best, best_report, objective = {"enabled": False, "demote_below": None, "retain_at_least": None}, original, None
    for high in highs:
        if high is not None and low is not None and high < low:
            continue
        policy = {"enabled": True, "demote_below": low, "retain_at_least": high}
        report, _ = summarize(rows, backgrounds, model, policy, predictions)
        positive = report["groups"]["confirmed-known"]["all"]
        negative = report["groups"]["labelled-false-signals"]["all"]
        eb = report["groups"]["catalogued-eb-signals"]["all"]
        if not positive["total_signals"] or not negative["total_signals"]:
            continue
        workload = report["background_workload"]
        if workload["proposed_review_hosts"] > workload["baseline_review_hosts"] + allowed_background:
            continue
        if positive["proposed_review_exact"] < positive["baseline_review_exact"] or negative["proposed_review_including_half_double"] > negative["baseline_review_including_half_double"]:
            continue
        if eb.get("proposed_review_including_half_double", 0) > eb.get("baseline_review_including_half_double", 0):
            continue
        key = (positive["proposed_review_exact"], positive["proposed_review_including_half_double"],
               -negative["proposed_review_including_half_double"] - eb.get("proposed_review_including_half_double", 0), -workload["proposed_review_hosts"],
               -(workload["added_review_hosts"] + workload["removed_review_hosts"]))
        if objective is None or key > objective:
            best, best_report, objective = policy, report, key
    positive = best_report["groups"]["confirmed-known"]["all"]
    negative = best_report["groups"]["labelled-false-signals"]["all"]
    eb = best_report["groups"]["catalogued-eb-signals"]["all"]
    if (not positive["total_signals"] or not negative["total_signals"]
            or (positive["proposed_review_exact"] <= positive["baseline_review_exact"]
                and positive["proposed_review_including_half_double"] <= positive["baseline_review_including_half_double"]
                and negative["proposed_review_including_half_double"] + eb.get("proposed_review_including_half_double", 0)
                    >= negative["baseline_review_including_half_double"] + eb.get("baseline_review_including_half_double", 0))):
        best, best_report = {"enabled": False, "demote_below": None, "retain_at_least": None}, original
    return best, best_report, {"ambiguous_labelled_candidates_excluded": ambiguous,
        "maximum_added_background_host_fraction": BACKGROUND_ADDITIONAL_FRACTION,
        "selection": "No tuning CP/KP/PC/APC baseline candidate lost; no tuning labelled false candidate added. PC/APC are protected decisions, not training positives. Maximize exact confirmed recovery, then alias-inclusive recovery, then minimize false-signal and background review workload."}


def complete(path, snap):
    hosts = path.with_name(path.stem + "-hosts.json")
    if not hosts.exists() and path.stem == "controls-baseline":
        hosts = path.with_name("control-cohort-manifest.json")
    if not hosts.exists():
        return False
    payload = json.loads(hosts.read_text())
    expected = {str(h["tic"]) for h in (payload["hosts"] if isinstance(payload, dict) else payload)}
    seen = set()
    with path.open("rb") as stream:
        used = 0
        for line in stream:
            if not line.endswith(b"\n") or used + len(line) > snap["bytes"]:
                break
            used += len(line)
            seen.add(TIC.search(line[:300]).group(1).decode())
    return expected == seen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    train = sub.add_parser("train")
    train.add_argument("--root", type=Path, required=True)
    train.add_argument("--name", default="baseline-single-sector")
    train.add_argument("--background", default="controls-baseline")
    train.add_argument("--eb", help="Separately frozen, disjoint catalogue of nonplanetary EB signals.")
    train.add_argument("--output", type=Path, required=True)
    train.add_argument("--provisional", action="store_true", help="Allow interim development/tuning only; disables sealed evaluation.")
    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("--root", type=Path, required=True)
    evaluate.add_argument("--freeze", type=Path, required=True)
    evaluate.add_argument("--partition", choices=["development", "tuning", "sealed-test"], required=True)
    evaluate.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    own_hash = sha(Path(__file__).read_bytes())
    if args.action == "train":
        sources = {"roster": args.name, "background": args.background}
        if args.eb:
            sources["eb"] = args.eb
        snapshots = {key: snapshot(args.root / (name + ".jsonl")) for key, name in sources.items()}
        if not args.provisional and not all(complete(args.root / (sources[k] + ".jsonl"), v) for k, v in snapshots.items()):
            parser.error("Wait for all frozen roster/control hosts, or use --provisional for an interim study.")
        development = list(read_rows(args.root / (args.name + ".jsonl"), "development", snapshots["roster"]))
        if args.eb:
            development += list(read_rows(args.root / (args.eb + ".jsonl"), "development", snapshots["eb"]))
        if len({r["tic"] for r in development}) != len(development):
            parser.error("Training catalogues overlap in host identity.")
        examples, ambiguous = labelled(development)
        model = fit(examples)
        tuning = list(read_rows(args.root / (args.name + ".jsonl"), "tuning", snapshots["roster"]))
        if args.eb:
            tuning += list(read_rows(args.root / (args.eb + ".jsonl"), "tuning", snapshots["eb"]))
        background = list(read_rows(args.root / (args.background + ".jsonl"), "tuning", snapshots["background"]))
        policy, tuning_report, choice = tune(tuning, background, model)
        descriptor = {"version": VERSION, "script_sha256": own_hash, "provisional": args.provisional,
            "sources": sources, "snapshots": snapshots, "model": model, "policy": policy, "selection": choice,
            "scientific_settings_sha256": {key: sha((args.root / (name + "-settings.json")).read_bytes()) for key, name in sources.items()},
            "training": {"partition": "development", "hosts": len(development), "labelled_candidates": len(examples),
                "positive_candidates": sum(r["label"] for r in examples), "ambiguous_candidates_excluded": ambiguous},
            "tuning_report": tuning_report,
            "scope": "Offline study only. Search detections, LEO metrics/verdicts unchanged. Labels use CP/KP versus FP/FA and optional independent EB signals, including scored half/double aliases; PC/APC are not training positives. No sealed outcomes used."}
        descriptor["freeze_sha256"] = sha(json.dumps(descriptor, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())
        write(args.output, descriptor)
        print(json.dumps({k: v for k, v in descriptor.items() if k not in {"model", "tuning_report"}}, indent=2))
    else:
        frozen = json.loads(args.freeze.read_text())
        claimed_hash = frozen.pop("freeze_sha256")
        if sha(json.dumps(frozen, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()) != claimed_hash:
            parser.error("Frozen descriptor changed.")
        if frozen["version"] != VERSION or frozen["script_sha256"] != own_hash:
            parser.error("Freeze the exact evaluator and policy before testing.")
        if args.partition == "sealed-test" and frozen["provisional"]:
            parser.error("Provisional experiments cannot inspect sealed outcomes.")
        if any(sha((args.root / (name + "-settings.json")).read_bytes()) != frozen["scientific_settings_sha256"][key]
               for key, name in frozen["sources"].items()):
            parser.error("Scientific experiment settings changed since freezing.")
        rows = list(read_rows(args.root / (frozen["sources"]["roster"] + ".jsonl"), args.partition, frozen["snapshots"]["roster"]))
        if "eb" in frozen["sources"]:
            rows += list(read_rows(args.root / (frozen["sources"]["eb"] + ".jsonl"), args.partition, frozen["snapshots"]["eb"]))
        background = list(read_rows(args.root / (frozen["sources"]["background"] + ".jsonl"), args.partition, frozen["snapshots"]["background"]))
        report, hosts = summarize(rows, background, frozen["model"], frozen["policy"])
        report.update(version=VERSION, partition=args.partition, provisional=frozen["provisional"], freeze_sha256=claimed_hash,
                      script_sha256=own_hash, paired_changes=bootstrap_changes(hosts),
                      interpretation="Recovery denominators retain failures and unobserved/out-of-range signals. Coverage is not a guarantee of measurable transit depth. Priority logits are not planet probabilities. No application policy changed.")
        write(args.output, report)
        print(json.dumps({k: v for k, v in report.items() if k != "changes"}, indent=2))


if __name__ == "__main__":
    main()
