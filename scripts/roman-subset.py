#!/usr/bin/env python3
"""Select exact source IDs from trusted local per-measurement Parquet partitions."""

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "worker"))
    for var in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"):
        os.environ[var] = "1"

    import pyarrow as pa
    from app.roman.cli import _json_object
    from app.roman.subset import SubsetLimits, subset_partitions

    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("partitions", nargs="+", type=Path, metavar="PARTITION.parquet")
    parser.add_argument("-o", "--output", required=True, type=Path)
    parser.add_argument(
        "--id",
        dest="ids",
        metavar="SOURCE_ID",
        action="append",
        default=[],
        help="Exact source ID. Repeat for more targets.",
    )
    parser.add_argument(
        "--roster", type=Path, help="UTF-8 CSV with a source_id header."
    )
    parser.add_argument(
        "--mapping",
        type=_json_object,
        help="Upload column mapping as a JSON object or file.",
    )
    parser.add_argument(
        "--defaults",
        type=_json_object,
        help="Known constants for absent fields as a JSON object or file.",
    )
    help_text = {
        "max_rows": "Selected measurements before deduplication",
        "max_bytes": "Byte limit for each of the staged CSV and final Parquet",
        "max_scan_rows": "Rows in candidate row groups",
        "max_scan_bytes": "Declared uncompressed bytes in projected column chunks",
        "batch_size": "Rows per input Arrow batch",
    }
    for name, default in asdict(SubsetLimits()).items():
        parser.add_argument(
            "--" + name.replace("_", "-"),
            type=int,
            default=default,
            help=f"{help_text[name]} (default {default}).",
        )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing output only after validation.",
    )
    parser.add_argument(
        "--progress", action="store_true", help="Report progress to stderr."
    )
    try:
        args = parser.parse_args()
        limits = SubsetLimits(**{name: getattr(args, name) for name in help_text})
        audit = subset_partitions(
            args.partitions,
            args.output,
            source_ids=args.ids,
            roster=args.roster,
            mapping=args.mapping,
            defaults=args.defaults,
            limits=limits,
            force=args.force,
            progress=(lambda message: print(message, file=sys.stderr, flush=True))
            if args.progress
            else None,
        )
    except (ValueError, OSError, pa.ArrowException) as exc:
        parser.error(str(exc))
    print(json.dumps(audit, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
