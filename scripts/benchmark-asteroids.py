#!/usr/bin/env python3
"""Reproducible public-astrometry benchmark. No Rubin credentials are needed.

prepare freezes metadata selection and source CSV hashes. Run dev, review the
method, freeze, then run test exactly once per declared implementation version.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/worker"))
from app.asteroids.archive import field_query, normalize, query
from app.asteroids.linker import DEFAULT_LIMITS, associate
from app.rubin.storage import atomic_json, digest, file_hash, now, read_json
import numpy as np


def interval(success, total):
    if not total:
        return None
    z = 1.959963984540054
    p = success / total
    center = (p + z*z / (2*total)) / (1 + z*z / total)
    half = z * math.sqrt(p*(1-p)/total + z*z/(4*total*total)) / (1 + z*z/total)
    return {"value": p, "lower": center-half, "upper": center+half, "n": total}


def source_hash():
    return digest({**{name: file_hash(ROOT / "services/worker/app/asteroids" / name)
                   for name in ("linker.py", "archive.py")}, "benchmark": file_hash(Path(__file__))})


def prepare(directory, existing=None):
    if (directory / "manifest.json").exists():
        raise SystemExit("Manifest already exists; use a new directory for a new version")
    if existing:
        with (existing / "dad-datasets.csv").open() as f:
            rows = list(csv.DictReader(f))
        selection_source = {"imported_metadata_sha256": file_hash(existing / "dad-datasets.csv")}
    else:
        rows, selection_source = query("select * from dad_dr2.movds where nexposures >= 4 order by dataset", directory / "cache")
    rows = [r for r in rows if 0 < int(r.get("ngrp") or 0) <= 800]
    nights = sorted({r["night"] for r in rows}, key=lambda n: hashlib.sha256(("asteroids-v1:"+n).encode()).hexdigest())[:24]
    selected = []
    for i, night in enumerate(nights):
        row = min((r for r in rows if r["night"] == night), key=lambda r: hashlib.sha256(r["dataset"].encode()).hexdigest())
        dataset = row["dataset"]
        path = directory / (dataset + ".csv")
        if existing and (existing / path.name).exists():
            path.write_bytes((existing / path.name).read_bytes())
            provenance = {"endpoint": "https://datalab.noirlab.edu/query/query", "query": field_query(dataset), "imported": True}
        else:
            data, provenance = query(field_query(dataset), directory / "cache")
            with path.open("w") as f:
                writer = csv.DictWriter(f, fieldnames=list(data[0]))
                writer.writeheader(); writer.writerows(data)
        selected.append({"dataset": dataset, "night": night, "split": "dev" if i < 6 else "test",
                         "sha256": file_hash(path), "source": provenance})
    manifest = {"version": "asteroids-v1", "created_at": now(), "selection_source": selection_source,
                "selection": "first 24 eligible nights by sha256(asteroids-v1:night), one field/night by sha256(dataset)", "fields": selected}
    atomic_json(directory / "manifest.json", manifest)
    print(json.dumps({"prepared_fields": len(selected), "manifest_sha256": file_hash(directory / "manifest.json")}))


def score(detections, labels, result):
    truth = {}
    for d in detections:
        if labels.get(d["id"]):
            truth.setdefault(labels[d["id"]], set()).add(d["exposure"])
    eligible = {key for key, frames in truth.items() if len(frames) >= 4}
    tp = fp = unresolved = 0
    recovered = set()
    errors = []
    for track in result["tracks"]:
        identities = [labels.get(i, "") for i in track["detection_ids"]]
        known = {i for i in identities if i}
        if len(known) > 1:
            fp += 1
        elif all(identities) and len(known) == 1:
            tp += 1; recovered.update(known)
            errors.append(track["prediction_error_arcsec"])
        else:
            unresolved += 1
    return {"true_associations": tp, "false_associations": fp, "unresolved_associations": unresolved,
            "known_objects": len(eligible), "recovered_objects": len(recovered & eligible),
            "missed_objects": len(eligible - recovered), "ambiguous_tracks": result["ambiguous_tracks"],
            "prediction_errors_arcsec": errors}


def controls(detections, seed):
    """Independent position scrambling, stationary sources, single-frame noise."""
    rng = np.random.default_rng(seed)
    # Fresh independent locations in the measured field, not merely permuting
    # the row order (which would leave the actual sky pattern unchanged).
    ra0 = detections[0]["ra"]
    ra = np.array([(d["ra"]-ra0+180) % 360-180 for d in detections])
    dec = np.array([d["dec"] for d in detections])
    shuffled = [{**d, "ra": float((ra0+rng.uniform(ra.min(),ra.max())) % 360),
                 "dec": float(rng.uniform(dec.min(),dec.max()))} for d in detections]
    exposure = {d["exposure"]: d["mjd_utc"] for d in detections}
    stationary = [(float((ra0+rng.uniform(ra.min(),ra.max()))%360),float(rng.uniform(dec.min(),dec.max()))) for _ in range(100)]
    for frame, t in exposure.items():
        for i, (a,d) in enumerate(stationary):
            shuffled.append({"id":f"stationary-{frame}-{i}","exposure":frame,"mjd_utc":t,"ra":a,"dec":d})
    return shuffled


def run(directory, split):
    manifest = read_json(directory / "manifest.json")
    if split == "test":
        frozen = read_json(directory / "freeze.json")
        if not frozen or frozen["source_sha256"] != source_hash() or frozen["manifest_sha256"] != file_hash(directory / "manifest.json"):
            raise SystemExit("Freeze this exact implementation and manifest before opening test results")
        if (directory / "test-report.json").exists():
            raise SystemExit("Test results already exist. Do not repeatedly tune against this test set.")
    fields, known_ids = [], set()
    for entry in manifest["fields"]:
        if entry["split"] != split:
            continue
        path = directory / (entry["dataset"] + ".csv")
        if file_hash(path) != entry["sha256"]:
            raise SystemExit("Input checksum mismatch")
        with path.open() as f:
            rows = list(csv.DictReader(f))
        detections, labels, _ = normalize(rows)
        known_ids.update(i for i in labels.values() if i)
        failure = None
        try:
            result = associate(detections)
        except ValueError as exc:
            result = {"tracks": [], "ambiguous_tracks": 0}
            failure = str(exc)
        counts = score(detections, labels, result)
        control_count, control_error = None, None
        try:
            if detections:
                seed = int(hashlib.sha256(entry["dataset"].encode()).hexdigest()[:8], 16)
                control_count = len(associate(controls(detections, seed))["tracks"])
        except ValueError as exc:
            control_error = str(exc)
        fields.append({"dataset":entry["dataset"],"night":entry["night"],"detections":len(detections),
                       "failure":failure,"control_false_tracks":control_count,"control_failure":control_error,**counts})
        print(entry["dataset"],counts["true_associations"],counts["false_associations"],counts["missed_objects"],failure,flush=True)
    keys = ["true_associations","false_associations","unresolved_associations","known_objects","recovered_objects","missed_objects","ambiguous_tracks"]
    totals = {key:sum(f[key] for f in fields) for key in keys}
    errors = [e for f in fields for e in f.pop("prediction_errors_arcsec")]
    tp, fp, u = [totals[k] for k in keys[:3]]
    precision, recall = interval(tp,tp+fp), interval(totals["recovered_objects"],totals["known_objects"])
    report = {"version":"asteroids-v1","split":split,"created_at":now(),"source_sha256":source_hash(),
        "manifest_sha256":file_hash(directory/"manifest.json"),"limits":asdict(DEFAULT_LIMITS),"totals":totals,"fields":fields,
        "precision_resolved":precision,"precision_conservative":interval(tp,tp+fp+u),"recall":recall,
        "prediction_error_arcsec": {"median":float(np.median(errors)),"p95":float(np.percentile(errors,95)),"n":len(errors)} if errors else None,
        "control_false_tracks":sum(f["control_false_tracks"] or 0 for f in fields),
        "control_fields_completed":sum(f["control_false_tracks"] is not None for f in fields),
        "targets_met_on_resolved_sample":bool(precision and recall and precision["value"]>=.99 and recall["value"]>=.9),
        "scope":"Association of preselected DAD detections; not pixel completeness, orbit accuracy, survey purity, or discovery yield",
        "confidence_note":"95% Wilson intervals treat tracks as independent; shared-field systematics can make them optimistic. Inspect per-field counts.",
        "known_ids":sorted(known_ids)}
    dev = read_json(directory / "dev-report.json")
    if split == "test" and dev:
        report["identities_shared_with_dev"] = len(known_ids & set(dev["known_ids"]))
    atomic_json(directory / f"{split}-report.json",report)
    print(json.dumps({k:v for k,v in report.items() if k not in {"known_ids","fields","limits"}},indent=2))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=["prepare","dev","freeze","test"])
    parser.add_argument("--directory",type=Path,default=ROOT/"runtime/asteroids-benchmark-v1")
    parser.add_argument("--import-research",type=Path)
    args=parser.parse_args();args.directory.mkdir(parents=True,exist_ok=True)
    if args.command=="prepare":prepare(args.directory,args.import_research)
    elif args.command=="freeze":
        if (args.directory/"freeze.json").exists():raise SystemExit("This benchmark is already frozen")
        atomic_json(args.directory/"freeze.json",{"source_sha256":source_hash(),"manifest_sha256":file_hash(args.directory/"manifest.json"),"frozen_at":now()})
    else:run(args.directory,args.command)


if __name__=="__main__":main()
