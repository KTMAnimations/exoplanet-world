#!/usr/bin/env python3
"""Find public Roman WFI exposure metadata across programs at one ICRS point."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import zipfile
import zlib


def _verified_target(path: Path) -> tuple[float, float, dict]:
    """Read the exported source only after checking the evidence manifest."""
    from app.roman.archive import _position
    from app.roman.observing_windows import _evidence, _unique

    # The existing reader bounds the central directory and the two JSON files.
    # Verify the remaining members by streaming them, never extracting files,
    # loading arrays or running any scripts in the ZIP.
    meta, metadata_sha = _evidence(path)
    try:
        with zipfile.ZipFile(path) as bundle:
            manifest = json.loads(
                bundle.read("manifest.json"), object_pairs_hook=_unique
            )
            files = manifest["files"]
            required = {
                "curve.npz",
                "metadata.json",
                "report_plot.py",
                "replay.py",
                "overview.png",
            }
            if (
                not isinstance(files, dict)
                or not required.issubset(files)
                or set(bundle.namelist()) != set(files) | {"manifest.json"}
                or files["metadata.json"]["sha256"] != metadata_sha
            ):
                raise ValueError("Incomplete Roman result ZIP.")
            remaining = 512 * 1024**2
            for name, record in files.items():
                entry = bundle.getinfo(name)
                if (
                    name == "manifest.json"
                    or entry.orig_filename != name
                    or entry.flag_bits & 1
                    or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
                    or entry.compress_type
                    not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or type(record["bytes"]) is not int
                    or record["bytes"] != entry.file_size
                    or entry.file_size > remaining
                ):
                    raise ValueError("Invalid or oversized Roman result ZIP member.")
                remaining -= entry.file_size
                with bundle.open(entry) as stream:
                    checksum = hashlib.file_digest(stream, "sha256").hexdigest()
                if checksum != record["sha256"]:
                    raise ValueError("Evidence member checksum mismatch.")
    except (
        KeyError,
        TypeError,
        EOFError,
        zlib.error,
        zipfile.BadZipFile,
        NotImplementedError,
    ) as exc:
        raise ValueError("Invalid per-result Roman ZIP.") from exc
    source = meta.get("source")
    if meta.get("data_kind") not in ("commissioning", "science", "imported"):
        raise ValueError(
            "Choose an observational result ZIP or specify a sky position."
        )
    if not isinstance(source, dict):
        raise ValueError("Missing source in the Roman result ZIP.")
    sid = source.get("source_id")
    if (
        not isinstance(sid, str)
        or not sid.strip()
        or not sid.isprintable()
        or len(sid) > 1024
    ):
        raise ValueError("Invalid source identifier in the Roman result ZIP.")
    ra, dec = source.get("ra_deg"), source.get("dec_deg")
    _position(ra, dec)
    return (
        ra,
        dec,
        {
            "source_id": sid,
            "metadata_sha256": metadata_sha,
            "data_kind": meta["data_kind"],
        },
    )


def main(argv=None) -> int:
    from app.roman.cli import _Parser, _finite, _progress, _save
    from app.roman.sky_history import sky_history

    parser = _Parser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument(
        "--result-zip", type=Path, help="Verified single-result evidence ZIP."
    )
    selection.add_argument(
        "--ra-deg", type=_finite, help="ICRS right ascension in degrees."
    )
    parser.add_argument("--dec-deg", type=_finite, help="ICRS declination in degrees.")
    parser.add_argument("--start-utc", help="Inclusive UTC start of exposure.")
    parser.add_argument("--end-utc", help="Exclusive UTC start cutoff.")
    parser.add_argument(
        "--limit",
        type=int,
        default=500,
        help="Newest public exposures to include, 1–5000.",
    )
    parser.add_argument(
        "--progress", action="store_true", help="Write JSON progress to stderr."
    )
    parser.add_argument("--pretty", action="store_true", help="Indent the JSON.")
    parser.add_argument("-o", "--output", type=Path, help="Save JSON to a new file.")
    parser.add_argument(
        "--force", action="store_true", help="Replace an existing output."
    )
    try:
        args = parser.parse_args(argv)
        if args.force and not args.output:
            raise ValueError("Specify --output when using --force.")
        if args.output and args.output.expanduser().exists() and not args.force:
            raise ValueError("Output exists. Choose a new path or pass --force.")
        source = {}
        if args.result_zip:
            if args.dec_deg is not None:
                raise ValueError("Choose a result ZIP or a coordinate pair.")
            path = args.result_zip.expanduser()
            if args.output and args.output.expanduser().resolve() == path.resolve():
                raise ValueError("Choose a separate output from the input ZIP.")
            ra, dec, source = _verified_target(path)
        else:
            if args.dec_deg is None:
                raise ValueError("Supply both --ra-deg and --dec-deg.")
            ra, dec = args.ra_deg, args.dec_deg
        result = sky_history(
            ra,
            dec,
            limit=args.limit,
            start_utc=args.start_utc,
            end_utc=args.end_utc,
            progress=_progress if args.progress else None,
        )
        result.update(source)
        text = json.dumps(result, indent=2 if args.pretty else None, allow_nan=False)
        if args.output:
            receipt = _save(args.output, (text + "\n").encode("utf-8"), args.force)
            print(
                json.dumps(
                    {
                        **receipt,
                        "matched_datasets": result["matched_datasets"],
                        "truncated": result["truncated"],
                        "warnings": result["warnings"],
                    }
                )
            )
        else:
            print(text)
        return 0
    except KeyboardInterrupt:
        print(json.dumps({"error": "Interrupted."}), file=sys.stderr)
        return 130
    except (ValueError, OSError, RuntimeError, OverflowError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    for variable in (
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "BLIS_NUM_THREADS",
    ):
        os.environ.setdefault(variable, "1")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "worker"))
    raise SystemExit(main())
