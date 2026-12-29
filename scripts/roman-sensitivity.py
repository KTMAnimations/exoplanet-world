#!/usr/bin/env python3
"""Run paired signal injections on local, published Roman light curves."""

import argparse
import json
import os
import sys
from pathlib import Path
from zipfile import BadZipFile


def main():
    for name in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        os.environ[name] = "1"
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "worker"))
    from app.roman.files import save
    from app.roman.sensitivity import (
        AuditConfig,
        DEFAULT_SCENARIOS,
        SCENARIOS,
        run_audit,
    )

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--workspace", type=Path, required=True, help="Existing Roman workspace root."
    )
    parser.add_argument(
        "--run", required=True, metavar="UUID", help="Completed run ID."
    )
    parser.add_argument(
        "--revision",
        type=int,
        help="Published revision number. Defaults to the latest.",
    )
    parser.add_argument(
        "--sources",
        type=int,
        default=16,
        help="Sample size without replacement. Default 16.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=1420,
        help="Sampling and injection seed. Default 1420.",
    )
    parser.add_argument(
        "--stratify",
        choices=("none", "precision"),
        default="none",
        help="Optionally spread draws across quartiles of reported relative error.",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        choices=SCENARIOS,
        help=f"Repeat to select scenarios. Defaults to {', '.join(DEFAULT_SCENARIOS)}.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        metavar="NEW_DIR",
        help="Write summary.json and records.json outside the input workspace. Otherwise print the summary.",
    )
    parser.add_argument(
        "--summary-only", action="store_true", help="Omit the local source ledger."
    )
    parser.add_argument(
        "--quiet", action="store_true", help="Suppress progress on stderr."
    )
    args = parser.parse_args()

    def log(message):
        if not args.quiet:
            print(message, file=sys.stderr, flush=True)

    try:
        root = args.workspace.expanduser().resolve(strict=True)
        output = args.output.expanduser().resolve() if args.output else None
        if output and (output.exists() or output.is_relative_to(root)):
            raise ValueError("Choose a new output directory outside the workspace.")
        cfg = AuditConfig(
            sources=args.sources,
            seed=args.seed,
            stratify=args.stratify,
            scenarios=tuple(args.scenario or DEFAULT_SCENARIOS),
        )
        result = run_audit(
            root, args.run, revision=args.revision, config=cfg, progress=log
        )
        summary = result["summary"]
        if output:
            output.mkdir(mode=0o700, parents=True, exist_ok=False)
            if not args.summary_only:
                save(output / "records.json", result["records"])
            save(output / "summary.json", summary)
            log(f"Saved {output / 'summary.json'}")
        else:
            print(json.dumps(summary, allow_nan=False, indent=2))
        if summary["failures"] or not summary["sampling"]["selected"]:
            print(
                "Audit incomplete. Review failures and sample eligibility in the summary.",
                file=sys.stderr,
            )
            return 1
        return 0
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        BadZipFile,
        EOFError,
        RuntimeError,
    ) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
