"""Local Roman campaigns. The hosted API never calls this module."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

from . import RAMP_POLICIES


class _UsageError(ValueError):
    pass


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        raise _UsageError(
            f"{self.prog}: {message.rstrip('.')}. See {self.prog} --help."
        )


def _finite(text: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected a number.") from exc
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("Expected a finite number.")
    return value


def _revision(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError("Revisions start at 1.")
    return int(text)


def _json_object(text: str) -> dict:
    """Accept an inline JSON object or a UTF-8 JSON file."""

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise _UsageError(f"Duplicate JSON key {key!r}.")
            result[key] = value
        return result

    try:
        data = (
            text
            if text.lstrip().startswith(("{", "["))
            else Path(text).expanduser().read_text("utf-8-sig")
        )
        obj = json.loads(
            data, object_pairs_hook=unique, parse_constant=_finite, parse_float=_finite
        )
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    if not isinstance(obj, dict):
        raise argparse.ArgumentTypeError("Expected a JSON object.")
    return obj


def _selection_flags(command):
    archive = command.add_argument_group("Roman WFI products")
    archive.add_argument("--program", type=int)
    archive.add_argument("--product", choices=("catalog", "image"))
    archive.add_argument("--detector", metavar="WFI06")
    archive.add_argument("--band", metavar="F146")
    archive.add_argument(
        "--start-utc", metavar="UTC", help="Inclusive ISO timestamp with Z."
    )
    archive.add_argument(
        "--end-utc", metavar="UTC", help="Exclusive ISO timestamp with Z."
    )
    archive.add_argument(
        "--visit",
        dest="visits",
        action="append",
        metavar="ID",
        help="Exact 19-digit visit ID. Repeat for multiple visits.",
    )
    archive.add_argument("--ra-deg", type=_finite, help="ICRS footprint selection.")
    archive.add_argument(
        "--dataset",
        dest="datasets",
        action="append",
        metavar="FILE_SET_NAME",
        help="Exact WFI detector exposure ID. Repeat for up to 200 exposures.",
    )
    archive.add_argument("--dec-deg", type=_finite)
    archive.add_argument("--max-exposures", type=int)
    return archive


def _request_flags(command):
    command.add_argument(
        "mode",
        nargs="?",
        choices=("demo", "benchmark", "upload", "commissioning", "archive"),
        help="Required unless set in --request.",
    )
    command.add_argument(
        "--request",
        type=_json_object,
        metavar="JSON",
        help='File or inline {"config": {...}, "local": {...}}. Flags override fields.',
    )
    command.add_argument("--name")
    command.add_argument("--search", choices=("both", "transit", "lensing"))
    command.add_argument("--max-sources", type=int)
    command.add_argument("--min-period-days", type=_finite)
    command.add_argument("--max-period-days", type=_finite)
    command.add_argument("--min-snr", type=_finite)
    command.add_argument(
        "--catalog-checks",
        action=argparse.BooleanOptionalAction,
        help="Opt in to querying public catalogs at shortlisted sky positions.",
    )
    command.add_argument("--seed", type=int, help="Demo or benchmark seed.")
    command.add_argument(
        "--trials", type=int, help="Number of injection or control trials."
    )
    command.add_argument(
        "--include-pixels",
        action=argparse.BooleanOptionalAction,
        help="Include synthetic pixel tests in a benchmark.",
    )

    archive = _selection_flags(command)
    archive.add_argument(
        "--ramp-policy",
        choices=RAMP_POLICIES,
        help="Image ramp policy. Uniform uses data + DUMO with the recovered mask for comparison.",
    )
    archive.add_argument(
        "--watch",
        action=argparse.BooleanOptionalAction,
        help="Track program 1420. Each execute runs at most one due check.",
    )

    local = command.add_argument_group("local inputs and settings")
    local.add_argument(
        "--curves", metavar="PATH", help="CSV or Parquet for upload or benchmark."
    )
    local.add_argument(
        "--sources", metavar="PATH", help="CSV or Parquet source roster."
    )
    local.add_argument(
        "--images",
        action="extend",
        nargs="+",
        metavar="ASDF",
        help="Local Level 2 images for archive mode. Implies --product image.",
    )
    local.add_argument("--psf", metavar="PATH", help="PSF file for image photometry.")
    local.add_argument(
        "--manifest",
        metavar="PATH",
        help="Product manifest JSON from inventory or a run ZIP.",
    )
    local.add_argument("--cache", metavar="DIR", help="Reusable MAST product cache.")
    local.add_argument(
        "--snapshot",
        dest="snapshots",
        action="append",
        metavar="PATH",
        help="Local catalog snapshot. Repeat for multiple catalogs.",
    )
    local.add_argument(
        "--offline",
        action=argparse.BooleanOptionalAction,
        help="Disable network access. Archive replay requires the manifest and data.",
    )
    local.add_argument("--workers", type=int, help="Parallel source searches, 1 to 32.")
    for key, help_text in (
        ("mapping", "Canonical curve column names to input names"),
        ("defaults", "Known values of absent curve columns"),
        ("transit", "TransitConfig overrides"),
        ("lensing", "LensConfig overrides"),
    ):
        local.add_argument(
            f"--{key}",
            type=_json_object,
            metavar="JSON",
            help=f"{help_text}, inline object or JSON file.",
        )


def _parser():
    # Accept global options on either side of the command. Suppressed defaults
    # prevent the child parser from replacing flags given before the command.
    common = _Parser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument(
        "--workspace",
        type=Path,
        metavar="DIR",
        help="Default workspace is runtime/roman.",
    )
    common.add_argument("--pretty", action="store_true", help="Indent JSON results.")
    parser = _Parser(
        prog="roman",
        parents=[common],
        description="Run and inspect local Roman searches. Results are JSON. No submissions are sent.",
        epilog="Start with python scripts/roman.py run demo --progress",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name, description, *, run=False, result=False):
        sub = commands.add_parser(
            name, parents=[common], help=description, description=description
        )
        if run:
            sub.add_argument("run_id", help="Run UUID from list or create.")
        if result:
            sub.add_argument("result_id", help="Use the id field of a result in show.")
        return sub

    for name, description in (
        ("run", "Create a run and execute one cycle in the foreground."),
        ("create", "Validate and queue a local run for later execution."),
        ("execute", "Process a queued run or a due watch for one cycle."),
    ):
        sub = add(name, description, run=name == "execute")
        if name != "execute":
            _request_flags(sub)
        if name != "create":
            sub.add_argument(
                "--progress", action="store_true", help="Write JSON progress to stderr."
            )

    sub = add("replay", "Reanalyze a completed WFI run ZIP as a new local run.")
    sub.add_argument("bundle", type=Path, help="Full archive or commissioning run ZIP.")
    sub.add_argument(
        "--cache",
        required=True,
        type=Path,
        metavar="DIR",
        help="Directory containing the pinned MAST products.",
    )
    sub.add_argument(
        "--download",
        action="store_true",
        help="Allow MAST downloads for missing products. Offline by default.",
    )
    sub.add_argument(
        "--psf",
        type=Path,
        metavar="FILE",
        help="Original PSF library, if the run used one.",
    )
    sub.add_argument(
        "--workers", type=int, default=1, help="Parallel source searches, 1 to 32."
    )
    sub.add_argument(
        "--progress", action="store_true", help="Write JSON progress to stderr."
    )

    sub = add(
        "inventory", "Query MAST metadata and byte counts without downloading products."
    )
    sub.add_argument("mode", choices=("commissioning", "archive"))
    _selection_flags(sub)
    sub.add_argument(
        "--progress", action="store_true", help="Write JSON progress to stderr."
    )
    sub.add_argument(
        "-o", "--output", type=Path, help="Save a product manifest and print a receipt."
    )
    sub.add_argument(
        "--force", action="store_true", help="Replace an existing manifest."
    )

    add("list", "List runs in this workspace.")
    add("status", "Read the current run state.", run=True)
    sub = add(
        "show", "Read a result page, run settings and benchmark summary.", run=True
    )
    sub.add_argument(
        "--filter",
        default="signals",
        choices=(
            "signals",
            "all",
            "transit",
            "lensing",
            "rising",
            "anomaly",
            "counterpart",
            "check_field",
            "inconclusive",
            "follow_up",
            "unreviewed",
            "rejected",
            "uncertain",
        ),
        help="Use all to include null searches and failed sources.",
    )
    sub.add_argument(
        "--revision",
        type=_revision,
        help="Read a completed revision. Defaults to the latest.",
    )
    sub.add_argument("--offset", type=int, default=0)
    sub.add_argument("--limit", type=int, default=50)
    sub.add_argument("--q", default="", help="Source ID substring.")
    sub = add("action", "Change a run. Use execute after resume or refresh.", run=True)
    sub.add_argument(
        "action", choices=("pause", "resume", "cancel", "refresh", "stop_watch")
    )

    add(
        "inspect",
        "Read the signal, diagnostics and follow-up evidence.",
        run=True,
        result=True,
    )
    sub = add(
        "review", "Record a human review. Does not send alerts.", run=True, result=True
    )
    sub.add_argument(
        "decision", choices=("unreviewed", "follow_up", "rejected", "uncertain")
    )
    sub.add_argument(
        "--note",
        help="Replace the note. Omit to keep it or pass an empty string to clear it.",
    )
    add(
        "catalogs",
        "Check this sky position against public catalogs. Offline runs use local data.",
        run=True,
        result=True,
    )
    add(
        "historical",
        "Check historical infrared variation using a prior ESO VIRAC2 catalog match.",
        run=True,
        result=True,
    )
    add(
        "ogle",
        "Test the optical timing of a nearby published OGLE-IV bulge eclipsing binary.",
        run=True,
        result=True,
    )
    sub = add(
        "check-images",
        "Re-extract a catalog signal using calibrated images of the same exposures.",
        run=True,
        result=True,
    )
    sub.add_argument("--max-exposures", type=int, default=48)
    sub.add_argument("--ramp-policy", choices=RAMP_POLICIES, default="recovered")
    sub.add_argument("--cache")
    sub.add_argument("--manifest")
    sub.add_argument("--psf")
    sub.add_argument("--offline", action="store_true")
    sub.add_argument("--progress", action="store_true")
    add(
        "refine",
        "Refine the transit separately after a measured prediction test.",
        run=True,
        result=True,
    )
    sub = add(
        "calibrate",
        "Estimate a conditional false-alarm rate for a detected transit by block permutation.",
        run=True,
        result=True,
    )
    sub.add_argument("--trials", type=int, help="Number of permutations, 1 to 10,000.")
    sub.add_argument("--seed", type=int, help="Seed for reproducible permutations.")
    sub.add_argument(
        "--block-days", type=_finite, help="Target block duration in days."
    )
    sub.add_argument(
        "--progress", action="store_true", help="Write JSON progress to stderr."
    )
    sub = add(
        "fit",
        "Refit a microlensing signal in its original time system.",
        run=True,
        result=True,
    )
    sub.add_argument("--epoch", type=_finite, help="Peak time in absolute days.")
    sub.add_argument(
        "--t-e-days", type=_finite, help="Einstein radius crossing time, days."
    )
    sub.add_argument("--u0", type=_finite, help="Impact parameter in Einstein radii.")
    sub.add_argument(
        "--anomaly-epoch", type=_finite, help="Anomaly time in absolute days."
    )
    sub.add_argument(
        "--binary",
        action=argparse.BooleanOptionalAction,
        help="Include a binary lens fit.",
    )
    sub = add(
        "follow-up",
        "Test a frozen transit or lens model on later observations.",
        run=True,
        result=True,
    )
    sub.add_argument("csv", type=Path, help="CSV for the same source and time system.")

    for name, description in (
        ("export", "Save the run ledger or a single result evidence ZIP."),
        ("plot", "Save a result figure as PNG."),
    ):
        sub = add(name, description, run=True, result=name == "plot")
        if name == "export":
            sub.add_argument("result_id", nargs="?", help="Omit for the run ZIP.")
            sub.add_argument(
                "--revision",
                type=_revision,
                help="Choose a completed revision for a run ZIP.",
            )
        else:
            sub.add_argument(
                "--kind",
                choices=(
                    "overview",
                    "events",
                    "residuals",
                    "pixels",
                    "history",
                    "ogle",
                    "field",
                ),
                default="overview",
            )
        sub.add_argument("-o", "--output", type=Path, required=True)
        sub.add_argument(
            "--force", action="store_true", help="Replace an existing output."
        )
    return parser


_LOCAL = {
    "curves",
    "mapping",
    "defaults",
    "sources",
    "psf",
    "snapshots",
    "images",
    "manifest",
    "cache",
    "offline",
    "transit",
    "lensing",
    "workers",
}


def _request(args):
    request = getattr(args, "request", None) or {}
    if set(request) - {"config", "local"} or not all(
        isinstance(v, dict) for v in request.values()
    ):
        raise _UsageError("Use --request with config and/or local JSON objects.")
    config = dict(request.get("config", {}))
    local = dict(request.get("local", {}))
    if not args.mode and not config.get("mode"):
        raise _UsageError("Provide a mode or set config.mode in --request.")
    if args.mode and config.get("mode", args.mode) != args.mode:
        raise _UsageError("The mode conflicts with config.mode in --request.")
    for field, value in vars(args).items():
        if (
            field
            in {
                "command",
                "workspace",
                "pretty",
                "request",
                "progress",
                "output",
                "force",
            }
            or value is None
        ):
            continue
        (local if field in _LOCAL else config)[field] = value
    if local.get("images") and config.setdefault("product", "image") != "image":
        raise _UsageError("Local images require --product image.")
    return config, local


def _save(path: Path, data: bytes, force: bool) -> dict:
    """Publish complete artifacts and never silently clobber another process's export."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            if force:
                os.replace(temp, path)
            else:
                os.link(temp, path)
        except FileExistsError as exc:
            raise ValueError(
                f"Output exists: {path}. Choose a new path or pass --force."
            ) from exc
        finally:
            temp.unlink(missing_ok=True)
    return {
        "path": str(path),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _progress(update):
    data = {"message": update} if isinstance(update, str) else update
    print(json.dumps(data, allow_nan=False), file=sys.stderr, flush=True)


def _execute(ws, run_id, progress):
    from .pipeline import execute
    from .replay_run import verify_replay, with_comparison

    try:
        origin = verify_replay(ws, run_id)
        run = execute(ws, run_id, progress=_progress if progress else None)
        return with_comparison(ws, run_id, run, origin=origin) if origin else run
    except KeyboardInterrupt:
        # Preserve the interrupted run's ID even when the pause races a completion.
        try:
            if ws.get(run_id)["state"] in {"queued", "running"}:
                ws.action(run_id, "pause")
        except (OSError, ValueError, RuntimeError):
            pass
        print(json.dumps({"error": "Interrupted.", "id": run_id}), file=sys.stderr)
        raise


def _inventory(args):
    from .acquisition import discover_products
    from .config import parse
    from .inventory import summarize_products

    if args.force and not args.output:
        raise _UsageError("Specify --output when using --force.")
    requested, _ = _request(args)
    config, _, _, _ = parse(requested, None, hosted=False)

    products, audit = discover_products(
        config, progress=_progress if args.progress else None
    )
    summary = summarize_products(products, audit)
    manifest = {
        "audit": audit,
        "summary": summary,
        "products": [p.to_dict() for p in products],
    }
    if args.output:
        saved = _save(
            args.output,
            json.dumps(manifest, allow_nan=False, sort_keys=True).encode(),
            args.force,
        )
        return {**saved, "audit": audit, "summary": summary}
    return manifest


def _dispatch(args):
    cmd = args.command
    if cmd == "inventory":
        return _inventory(args)

    from .workspace import Workspace

    ws = Workspace(getattr(args, "workspace", Path("runtime/roman")).expanduser())
    if cmd == "replay":
        from .replay_run import create_replay

        run = create_replay(
            ws,
            args.bundle,
            cache=args.cache,
            psf=args.psf,
            workers=args.workers,
            download=args.download,
        )
        return _execute(ws, run["id"], args.progress)
    if cmd in {"run", "create"}:
        config, local = _request(args)
        run = ws.create(config, local=local)
        if cmd == "create":
            return run
        return _execute(ws, run["id"], args.progress)
    if cmd == "list":
        return {"runs": ws.list_runs()}

    run_id = args.run_id
    if cmd == "execute":
        return _execute(ws, run_id, args.progress)
    if cmd == "status":
        return ws.get(run_id)
    if cmd == "show":
        from .replay_run import with_comparison

        page = ws.detail(
            run_id,
            filter=args.filter,
            offset=args.offset,
            limit=args.limit,
            q=args.q,
            revision=args.revision,
        )
        return with_comparison(ws, run_id, page)
    if cmd == "action":
        return ws.action(run_id, args.action)

    result_id = args.result_id
    if cmd == "check-images":
        from .image_check import create_check

        local = {
            k: getattr(args, k)
            for k in ("cache", "manifest", "psf", "offline")
            if getattr(args, k, None)
        }
        child = create_check(
            ws,
            run_id,
            result_id,
            max_exposures=args.max_exposures,
            ramp_policy=args.ramp_policy,
            local=local,
        )
        return _execute(ws, child["id"], args.progress)
    if cmd == "inspect":
        return ws.result(run_id, result_id)
    if cmd == "export":
        if result_id and args.revision is not None:
            raise _UsageError(
                "A result ID already identifies the revision. Omit --revision."
            )
        data = ws.export(run_id, result_id, revision=args.revision)
        return _save(args.output, data, args.force)
    if cmd == "plot":
        return _save(args.output, ws.plot(run_id, result_id, args.kind), args.force)

    payload = {"action": cmd.replace("-", "_")}
    if cmd == "review":
        note = args.note
        if note is None:
            note = ws.result(run_id, result_id)["review"]["note"]
        payload.update(decision=args.decision, note=note)
    elif cmd == "follow-up":
        # Keep original line endings for the measurement digest. A UTF-8 BOM
        # can add three bytes beyond the worker's limit on decoded text.
        limit = 8 * 1024**2
        with args.csv.expanduser().open("rb") as stream:
            data = stream.read(limit + 4).removeprefix(b"\xef\xbb\xbf")
        if len(data) > limit:
            raise ValueError("Follow-up CSV must be at most 8 MiB.")
        payload["light_curve_csv"] = data.decode("utf-8")
    elif cmd in {"fit", "calibrate"}:
        keys = (
            ("epoch", "t_e_days", "u0", "anomaly_epoch", "binary")
            if cmd == "fit"
            else ("trials", "seed", "block_days")
        )
        for key in keys:
            if (value := getattr(args, key)) is not None:
                payload[key] = value
    if cmd == "calibrate" and args.progress:
        return ws.update_result(run_id, result_id, payload, progress=_progress)
    return ws.update_result(run_id, result_id, payload)


def main(argv=None) -> int:
    try:
        args = _parser().parse_args(argv)
        # Set defaults before importing NumPy. Parallelism is across stars.
        for key in (
            "OPENBLAS_NUM_THREADS",
            "OMP_NUM_THREADS",
            "MKL_NUM_THREADS",
            "VECLIB_MAXIMUM_THREADS",
            "NUMEXPR_NUM_THREADS",
            "BLIS_NUM_THREADS",
        ):
            os.environ.setdefault(key, "1")
        # Keep dependency diagnostics away from machine-readable stdout.
        with redirect_stdout(sys.stderr):
            result = _dispatch(args)
        print(
            json.dumps(
                result,
                allow_nan=False,
                indent=2 if getattr(args, "pretty", False) else None,
            )
        )
        return int(
            args.command in {"run", "execute", "replay", "check-images"}
            and result["state"] == "failed"
        )
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2 if isinstance(exc, _UsageError) else 1


if __name__ == "__main__":
    raise SystemExit(main())
