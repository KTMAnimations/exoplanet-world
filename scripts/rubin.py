#!/usr/bin/env python3
"""Run the same private Rubin experiment pipeline locally, without a web server."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import sys
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "worker"))
from app.rubin.adapter import RubinArchive, RubinError
from app.rubin.catalog import background_roster, reference_roster
from app.rubin.benchmark import compare_at_false_alarm
from app.rubin.experiment import Experiment, export, freeze
from app.rubin.models import ExperimentConfig
from app.rubin.storage import atomic_json, now, read_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("runtime/rubin-local"), help="Private cache, checkpoints and evidence")
    parser.add_argument("--token-file", type=Path, help="Read RSP token from a private local file; otherwise use RSP_TOKEN")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="Synthetic software check, no token")
    demo.add_argument("--injections", type=int, default=2)
    commands.add_parser("smoke", help="Check auth/schema and retrieve the official DP2 RR Lyrae example")
    run = commands.add_parser("run", help="Run a frozen JSON experiment configuration")
    run.add_argument("config", type=Path)
    resume = commands.add_parser("resume", help="Continue completed-case checkpoints")
    resume.add_argument("job")
    resume.add_argument("--retry-failed", action="store_true")
    status = commands.add_parser("status")
    status.add_argument("job", nargs="?")
    freeze_parser = commands.add_parser("freeze", help="Freeze policy before any sealed test")
    freeze_parser.add_argument("job")
    calibrate = commands.add_parser("calibrate", help="Choose matched-null thresholds using development/tuning hosts only")
    calibrate.add_argument("job")
    calibrate.add_argument("--false-alarm", type=float, default=.05)
    calibrate.add_argument("--output", type=Path, required=True)
    heldout = commands.add_parser("heldout", help="Run the same frozen policy on tuning or sealed hosts")
    heldout.add_argument("job")
    heldout.add_argument("--split", choices=["tuning", "sealed"], default="sealed")
    download = commands.add_parser("export")
    download.add_argument("job")
    download.add_argument("output", type=Path)
    prepare_parser = commands.add_parser("prepare", help="Freeze a pilot roster from Rubin catalogue positions and public reference catalogues")
    catalog_parser = commands.add_parser("catalog", help="Prepare public known-planet/FP references without an RSP token")
    for command in (prepare_parser, catalog_parser):
        command.add_argument("--ra", type=float, required=True)
        command.add_argument("--dec", type=float, required=True)
        command.add_argument("--radius", type=float, default=.2)
        command.add_argument("--output", type=Path, required=True)
    prepare_parser.add_argument("--background-stars", type=int, default=50)
    prepare_parser.add_argument("--injections", type=int, default=8)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.umask(0o077)
    if args.token_file:
        if args.token_file.stat().st_mode & 0o077:
            raise RubinError("The token file must be private: chmod 600 before use")
        os.environ["RSP_TOKEN"] = args.token_file.read_text().strip()
    def directory(job):
        return root / "jobs" / str(UUID(job))
    with (root / ".cli.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RubinError("Another local Rubin command is using this workspace") from None
        if args.command == "status":
            paths = [directory(args.job)] if args.job else sorted((root / "jobs").glob("*"))
            for path in paths:
                print(json.dumps({"job": path.name, "status": read_json(path / "local-status.json"),
                                  "progress": read_json(path / "progress.json")}))
            return
        if args.command in {"prepare", "catalog"}:
            targets, references = reference_roster(args.ra, args.dec, args.radius)
            background = None
            if args.command == "prepare":
                extra, background = background_roster(RubinArchive(root / "cache"), args.ra, args.dec, args.radius, args.background_stars)
                targets += extra
            if not targets:
                raise RubinError("No reference targets in this field; use prepare with a background sample or choose another field")
            config = ExperimentConfig(mode="benchmark", targets=targets, injections_per_host=getattr(args, "injections", 8))
            atomic_json(args.output, config.model_dump())
            atomic_json(args.output.with_suffix(".sources.json"), {"references": references, "background": background})
            print(f"Saved {len(targets)} roster entries to {args.output}; inspect coordinates and epoch provenance before freezing")
            return
        if args.command == "export":
            with args.output.open("w+b") as stream:
                export(directory(args.job), output=stream)
            args.output.chmod(0o600)
            print(args.output)
            return
        if args.command == "freeze":
            print(freeze(directory(args.job), root / "plans"))
            return
        if args.command == "calibrate":
            path = directory(args.job)
            report = read_json(path / "report.json")
            if not report or report["split"] == "sealed" or report["mode"] not in {"demo", "benchmark"}:
                raise RubinError("Calibrate only on a completed development or tuning benchmark")
            if not 0 < args.false_alarm < .5:
                raise RubinError("Choose a false-alarm target between zero and 0.5")
            comparison = compare_at_false_alarm(report["cases"], budgets=[args.false_alarm])[0]
            if comparison["status"] != "comparable":
                raise RubinError("Too few common Gaussian controls or no qualifying threshold; enlarge the tuning cohort")
            config = read_json(path / "config.json")
            config.update(variant_snr_thresholds={k: v["snr_threshold"] for k, v in comparison["operating_points"].items()},
                          frozen_plan_sha256=None)
            atomic_json(args.output, ExperimentConfig.model_validate(config).model_dump())
            atomic_json(args.output.with_suffix(".calibration.json"), comparison)
            print(f"Saved calibrated configuration to {args.output}. Run it on the same split, then freeze that run before opening sealed hosts.")
            return
        if args.command == "resume":
            path = directory(args.job)
            config = ExperimentConfig.model_validate(read_json(path / "config.json"))
            if args.retry_failed:
                for case in (path / "cases").glob("*.json"):
                    if read_json(case, {}).get("state") == "failed":
                        case.unlink()
        else:
            path = directory(str(uuid4()))
            if args.command == "heldout":
                previous = directory(args.job)
                frozen = read_json(previous / "freeze.json")
                if not frozen:
                    raise RubinError("Freeze the development/tuning experiment before a held-out run")
                config = ExperimentConfig.model_validate({**read_json(previous / "config.json"), "split": args.split,
                                                          "frozen_plan_sha256": frozen["sha256"]})
            elif args.command == "run":
                config = ExperimentConfig.model_validate(read_json(args.config))
            elif args.command == "demo":
                config = ExperimentConfig(mode="demo", injections_per_host=args.injections)
            else:
                config = ExperimentConfig(mode="smoke")
        print(f"Experiment {path.name}\nPrivate workspace: {path}", flush=True)
        last = [None]
        def progress(stage, detail):
            marker = (stage, detail.get("host"), detail.get("case"), detail.get("variant"))
            if marker != last[0]:
                print(f"{stage}: {detail.get('host', '')} {detail.get('case', '')} {detail.get('variant', '')}", flush=True)
                last[0] = marker
        try:
            atomic_json(path / "local-status.json", {"state": "running", "updated_at": now()})
            report = Experiment(path, root / "cache", root / "plans", checkpoint=progress).run(config)
            atomic_json(path / "local-status.json", {"state": report["status"], "updated_at": now()})
            print(json.dumps({"job": path.name, "status": report["status"], "synthetic": report["synthetic"],
                              "selected_hosts": report["selected_hosts"], "report": str(path / "report.json")}, indent=2))
        except (Exception, KeyboardInterrupt):
            atomic_json(path / "local-status.json", {"state": "paused_or_failed", "updated_at": now()})
            print(f"Completed cases are saved. Resume with: python scripts/rubin.py --root {root} resume {path.name}", file=sys.stderr)
            raise


if __name__ == "__main__":
    try:
        main()
    except (RubinError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
    except KeyboardInterrupt:
        raise SystemExit(130)
