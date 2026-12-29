"""One local inventory, bounded transfer and offline search per field and detector."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import shlex
import shutil
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import RampPolicy, acquisition, archive, pipeline
from .config import parse, utc_string, utc_time
from .files import digest, file_sha, lock, optional, read, save, temporary
from .ingest import read_sources
from .workspace import Workspace

_ID = r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}$"
_ERRORS = (OSError, ValueError, RuntimeError)
_SIGNAL = (
    "source_id kind disposition snr epoch time_system period_days duration_hours depth "
    "event_count usable total ra_deg dec_deg flags"
).split()
_CONTEXT = (
    "campaign_id field program band product detector data_kind "
    "status coverage partial run_id revision"
).split()


class Pointing(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    )
    id: str = Field(pattern=_ID)
    detectors: list[str] = Field(min_length=1, max_length=18)
    visits: list[str] = Field(default_factory=list, max_length=1000)
    ra_deg: float | None = None
    dec_deg: float | None = None
    start_utc: str | None = None
    end_utc: str | None = None
    sources: str | None = None


class Plan(BaseModel):
    model_config = Pointing.model_config
    id: str = Field(pattern=_ID)
    program: int
    band: str
    product: Literal["catalog", "image"] = "catalog"
    ramp_policy: RampPolicy | None = None
    search: Literal["transit", "lensing", "both"] = "both"
    min_period_days: float = 0.5
    max_period_days: float = 10.0
    min_snr: float = 7.0
    max_exposures: int
    max_sources: int
    workers: int = Field(default=1, ge=1, le=32)
    fields: list[Pointing] = Field(min_length=1, max_length=1000)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Repeated JSON key {key!r}.")
        result[key] = value
    return result


def _input(path):
    return json.loads(path.read_text("utf-8-sig"), object_pairs_hook=_unique)


def _plan(path):
    plan = Plan.model_validate(_input(path))
    common = plan.model_dump(exclude={"id", "fields", "workers"}, exclude_none=True)
    items, names, selections = {}, set(), set()
    for field in plan.fields:
        if field.id.casefold() in names:
            raise ValueError("Field IDs must be unique, ignoring case.")
        names.add(field.id.casefold())
        if len(set(field.detectors)) != len(field.detectors) or len(
            set(field.visits)
        ) != len(field.visits):
            raise ValueError(f"{field.id} repeats a detector or visit ID.")
        sky = (field.ra_deg, field.dec_deg, field.start_utc, field.end_utc)
        if not (
            field.visits
            and all(v is None for v in sky)
            or not field.visits
            and all(v is not None for v in sky)
        ):
            raise ValueError(
                f"{field.id} requires exact visits or both sky coordinates and a UTC window."
            )
        roster = {}
        if field.sources is not None:
            path_in = (path.parent / Path(field.sources).expanduser()).resolve(
                strict=True
            )
            sources = read_sources(path_in, limit=plan.max_sources)
            roster = dict(
                path=str(path_in),
                sha256=sources[0].metadata["roster_sha256"],
                count=len(sources),
            )
        pointing = field.model_dump(
            exclude={"id", "detectors", "sources"}, exclude_none=True
        )
        pointing["visits"].sort()
        for detector in field.detectors:
            key = f"{field.id}.{detector}"
            cfg, _, _, _ = parse(
                {"mode": "archive", **common, **pointing, "detector": detector},
                None,
                hosted=False,
            )
            selector = digest([cfg, roster.get("sha256")])
            if selector in selections:
                raise ValueError(
                    f"{key} duplicates another field's selection and roster."
                )
            selections.add(selector)
            items[key] = dict(field=field.id, config=cfg, roster=roster)
    return plan, items


def _selection(cfg, folder, key, progress):
    """A local snapshot must cover exactly this query. It is never a live fallback."""
    if folder is None:
        products, audit = acquisition.discover_products(cfg, progress=progress)
        pins = {}
    else:
        data = _input(folder.expanduser() / (key + ".json"))
        try:
            products = [archive.Product.from_dict(row) for row in data["products"]]
            audit, pins = data["audit"], data.get("sha256", {})
            target = [cfg["ra_deg"], cfg["dec_deg"]] if "ra_deg" in cfg else None
            valid = (
                audit["program"] == cfg["program"]
                and audit["detector"] == cfg["detector"]
                and audit["band"] == cfg["band"]
                and audit["kind"] == cfg["product"]
                and sorted(audit["visits"]) == cfg["visits"]
                and audit.get("target") == target
                and all(
                    (utc_time(audit[k]) if audit.get(k) else None)
                    == (utc_time(cfg[k]) if k in cfg else None)
                    for k in ("start_utc", "end_utc")
                )
                and audit["returned_products"] == len(products)
                and audit["bytes"] == sum(p.size for p in products)
                and isinstance(pins, dict)
                and isinstance(audit.get("missing_products", []), list)
                and all(re.fullmatch(r"[a-f0-9]{64}", v) for v in pins.values())
                and pins.keys() <= {p.filename for p in products}
            )
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("Malformed inventory snapshot.") from exc
        if not valid:
            raise ValueError(
                "The inventory snapshot does not match the requested selection."
            )
    if (
        len(products) > cfg["max_exposures"]
        or len({p.dataset for p in products}) != len(products)
        or any(
            (p.program, p.detector, p.band, p.kind)
            != (cfg["program"], cfg["detector"], cfg["band"], cfg["product"])
            or (cfg["visits"] and p.visit_id not in cfg["visits"])
            or (
                "start_utc" in cfg
                and not utc_time(cfg["start_utc"])
                <= utc_time(p.start_utc)
                < utc_time(cfg["end_utc"])
            )
            for p in products
        )
    ):
        raise ValueError(
            "Products exceed the exposure limit or conflict with the field request."
        )
    products.sort(key=lambda p: (p.start_utc, p.dataset))
    return {"products": [p.to_dict() for p in products], "audit": audit, "sha256": pins}


def _cache_check(cache, product, pin):
    """Separate locally named files from receipt-backed MAST cache entries."""
    flat = cache / product.filename
    if flat.is_file():
        if flat.stat().st_size != product.size:
            raise ValueError(f"Wrong local file size for {product.filename}.")
        actual = file_sha(flat)
        if pin and pin != actual:
            raise ValueError(f"Local bytes changed for {product.filename}.")
        return "flat", actual
    if (cache / product.revision).is_dir():
        try:
            path = archive.download(product, cache, offline=True, expected_sha256=pin)
            return "verified", archive.download_receipt(path)["sha256"]
        except archive.ArchiveError:
            pass
    return "missing", None


class Campaign:
    def __init__(self, args):
        self.args = args
        self.plan, self.items = _plan(args.plan.expanduser().resolve())
        self.ws = Workspace(args.workspace.expanduser())
        self.root = self.ws.root / ".campaigns" / self.plan.id.lower()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def progress(self, message):
        if self.args.progress:
            event = message if isinstance(message, dict) else {"message": message}
            print(json.dumps(event), file=sys.stderr, flush=True)

    def save(self):
        save(self.root / "state.json", self.state, sync=True)

    def load(self):
        prev = optional(self.root / "state.json")
        identity = digest([self.plan.id, self.plan.workers, self.items])
        cache = self.args.cache or (
            Path(prev["cache"]) if prev else self.ws.root / ".products"
        )
        self.cache = cache.expanduser().resolve()
        if self.cache.exists() and not self.cache.is_dir():
            raise ValueError("The product cache must be a directory.")
        if prev:
            if self.args.action == "inventory" and self.args.inventory_dir:
                raise ValueError(
                    "Use --refresh with --inventory-dir to replace a saved inventory."
                )
            if prev["plan_sha256"] != identity or prev["cache"] != str(self.cache):
                raise ValueError(
                    "Campaign settings, roster or cache changed. Use a new campaign ID."
                )
        elif self.args.action != "inventory":
            raise ValueError(
                "Inventory this plan before execution, refresh or reporting."
            )
        self.state = prev or dict(
            id=self.plan.id,
            plan_sha256=identity,
            cache=str(self.cache),
            pins={},
            fields={},
        )
        # Atomic JSON storage sorts object keys. The plan defines execution order.
        self.fields = {k: self.state["fields"][k] for k in self.items} if prev else {}
        self.state["fields"] = self.fields

    def inventory(self):
        # Commit a complete pass at once. An interrupt cannot mix two polls.
        rows = {}
        folder = self.args.inventory_dir
        if folder is None and self.state.get("origin") == "snapshot":
            if not self.state.get("inventory_dir"):
                raise ValueError(
                    "Repeat --inventory-dir to refresh this snapshot campaign."
                )
            folder = Path(self.state["inventory_dir"])
        if folder is not None:
            folder = folder.expanduser().resolve()
        for key, item in self.items.items():
            old = self.fields.get(key, {})
            row = dict(
                field=item["field"],
                detector=item["config"]["detector"],
                prior_run_ids=old.get("prior_run_ids", []).copy(),
            )
            self.progress(f"Inventorying {key}.")
            try:
                data = _selection(item["config"], folder, key, self.progress)
                products, audit = data["products"], data["audit"]
                fingerprint = digest([p["revision"] for p in products])
                selection = digest(data)
                save(self.root / "selections" / f"{selection}.json", data, sync=True)
                missing = set(item["config"]["visits"]) - {
                    p["visit_id"] for p in products
                }
                full = (
                    audit.get("complete") is True
                    and audit.get("scan_complete") is True
                    and not (
                        missing
                        or audit.get("truncated")
                        or audit.get("missing_products")
                        or audit.get("page_count_changes")
                    )
                )
                row.update(
                    selection=selection,
                    fingerprint=fingerprint,
                    status="ready" if products else "missing",
                    products=len(products),
                    bytes=sum(p["size"] for p in products),
                    coverage="complete"
                    if full and products
                    else ("partial" if products else "missing"),
                    scan_complete=audit.get("scan_complete"),
                    truncated=audit.get("truncated"),
                    missing_products=len(audit.get("missing_products", [])),
                    missing_visits=sorted(missing),
                    checked_utc=audit.get("checked_utc"),
                    start_utc=products[0]["start_utc"] if products else None,
                    end_utc=products[-1]["end_utc"] if products else None,
                )
                if old.get("fingerprint") == fingerprint:
                    if old.get("run_id"):
                        for k in ("run_id", "manifest", "request_sha256"):
                            row[k] = old[k]
                    elif old.get("status") == "paused":
                        row["status"] = "paused"
                elif old.get("run_id"):
                    row["prior_run_ids"].append(old["run_id"])
            except _ERRORS as exc:
                row = {
                    **old,
                    **row,
                    "status": "failed",
                    "inventory_error": str(exc),
                    "coverage": "unknown",
                }
            rows[key] = row
        self.state.update(
            fields=rows,
            inventory_utc=utc_string(),
            origin="snapshot" if folder else "MAST",
            inventory_dir=str(folder) if folder else None,
        )
        self.fields = rows

    def current(self, row):
        if row.get("inventory_error") or row.get("processing_error"):
            return "failed"
        if row.get("run_id"):
            return self.ws.get(row["run_id"])["state"]
        return row["status"]

    def selection(self, key):
        name = self.fields[key]["selection"]
        data = read(self.root / "selections" / f"{name}.json")
        if digest(data) != name:
            raise ValueError(f"{key} inventory changed. Refresh it before proceeding.")
        return data

    def verify(self, key, row):
        path = self.ws.path(row["run_id"])
        local = self.ws.options(path)
        if (
            digest([read(path / "config.json"), local]) != row["request_sha256"]
            or not local["offline"]
            or digest(read(Path(local["manifest"]))) != row["manifest"]
        ):
            raise ValueError("Campaign run settings or manifest changed.")
        if (
            local.get("sources")
            and file_sha(Path(local["sources"])) != self.items[key]["roster"]["sha256"]
        ):
            raise ValueError("Saved campaign roster changed.")

    def prepare(self):
        """Deduplicate transfers and check all inputs before authorizing any bytes."""
        self.pending, self.missing = [], set()
        seen, ready, sizes = {}, set(), dict(verified=0, flat=0, missing=0)
        pins = self.state["pins"]
        flat = self.state.setdefault("flat_revisions", {})
        allowed = {"ready", "queued", "running"}
        if self.args.action == "resume":
            allowed.update({"failed", "paused"})
        for key, row in self.fields.items():
            if row.get("inventory_error") or not row.get("products"):
                continue
            data = self.selection(key)
            pending = self.current(row) in allowed
            if pending:
                if row.get("run_id"):
                    self.verify(key, row)
                self.pending.append(key)
            for item in data["products"]:
                p = archive.Product.from_dict(item)
                rev = p.revision
                if seen.setdefault(p.filename, rev) != rev:
                    raise ValueError(
                        f"Conflicting revisions for {p.filename}. Refresh the inventory."
                    )
                pin = data["sha256"].get(p.filename)
                if pin and pins.setdefault(rev, pin) != pin:
                    raise ValueError(f"Conflicting SHA-256 pins for {p.filename}.")
                if not pending or rev in ready:
                    continue
                kind, value = _cache_check(self.cache, p, pins.get(rev))
                if kind == "flat":
                    other = flat.get(p.filename)
                    if other and other != rev and pins[other] == value and not pin:
                        raise ValueError(
                            f"Local {p.filename} still carries the previous revision. Supply verified replacement bytes."
                        )
                    flat[p.filename] = rev
                if value:
                    pins[rev] = value
                else:
                    self.missing.add(rev)
                sizes[kind] += p.size
                ready.add(rev)
        rate = self.args.bytes_per_second
        self.state["cost"] = dict(
            pending_fields=len(self.pending),
            unique_products=len(ready),
            product_bytes=sum(sizes.values()),
            verified_cache_bytes=sizes["verified"],
            flat_cache_bytes=sizes["flat"],
            transfer_bytes=sizes["missing"],
            assumed_bytes_per_second=rate,
            estimated_transfer_seconds=(sizes["missing"] + rate - 1) // rate
            if rate
            else None,
            reserved_bytes=0,
            cap_bytes=self.args.max_bytes,
        )
        self.save()

    def fetch(self, p):
        # A failed attempt consumes its whole reservation. No automatic retries,
        # including when two field selections overlap on the same product.
        cost = self.state["cost"]
        if cost["reserved_bytes"] + p.size > cost["cap_bytes"]:
            raise ValueError("Transfer exceeds the remaining byte budget.")
        cost["reserved_bytes"] += p.size
        path = archive.download(
            p,
            self.cache,
            max_bytes=p.size,
            attempts=1,
            progress=self.progress,
            expected_sha256=self.state["pins"].get(p.revision),
        )
        receipt = archive.download_receipt(path)
        self.state["pins"][p.revision] = receipt["sha256"]

    def start(self, key, row, data):
        item = self.items[key]
        frozen = {
            **data,
            "sha256": {
                p["filename"]: self.state["pins"][p["revision"]]
                for p in data["products"]
            },
        }
        manifest = digest(frozen)
        location = self.root / "manifests" / f"{manifest}.json"
        save(location, frozen, sync=True)
        local = {
            "cache": str(self.cache),
            "manifest": str(location),
            "offline": True,
            "workers": self.plan.workers,
        }
        roster = item["roster"]
        if roster:
            src = Path(roster["path"])
            target = self.root / "rosters" / (roster["sha256"] + src.suffix)
            if not target.exists():
                with src.open("rb") as source, temporary(target, sync=True) as stream:
                    shutil.copyfileobj(source, stream)
                    stream.flush()
                    if file_sha(Path(stream.name)) != roster["sha256"]:
                        raise ValueError("Roster changed after planning.")
            local["sources"] = str(target)
        config = {
            k: v
            for k, v in item["config"].items()
            if k not in {"visits", "ra_deg", "dec_deg", "start_utc", "end_utc"}
        }
        run = self.ws.create({**config, "name": f"{self.plan.id} {key}"}, local=local)
        path = self.ws.path(run["id"])
        row.update(
            run_id=run["id"],
            manifest=manifest,
            request_sha256=digest([read(path / "config.json"), self.ws.options(path)]),
        )
        self.save()

    def search(self):
        errors = {}
        for key in self.pending:
            row = self.fields[key]
            row.pop("processing_error", None)
            self.progress(f"Processing {key}.")
            try:
                data = self.selection(key)
                for product in data["products"]:
                    rev = product["revision"]
                    if rev in errors:
                        raise ValueError(errors[rev])
                    if rev in self.missing:
                        try:
                            self.missing.remove(rev)
                            self.fetch(archive.Product.from_dict(product))
                        except _ERRORS as exc:
                            errors[rev] = str(exc)
                            raise
                if not row.get("run_id"):
                    self.start(key, row, data)
                run_id = row["run_id"]
                self.verify(key, row)
                status = self.ws.get(run_id)["state"]
                if status in {"failed", "paused"} and self.args.action == "resume":
                    self.ws.action(run_id, "resume")
                pipeline.execute(
                    self.ws,
                    run_id,
                    progress=self.progress if self.args.progress else None,
                )
            except KeyboardInterrupt:
                if row.get("run_id") and self.ws.get(row["run_id"])["state"] in {
                    "running",
                    "queued",
                }:
                    self.ws.action(row["run_id"], "pause")
                elif not row.get("run_id"):
                    row["status"] = "paused"
                raise
            except _ERRORS as exc:
                row["processing_error"] = str(exc)
            finally:
                self.save()

    def results(self, field):
        run_id = field["run_id"]
        command = [
            "python",
            "scripts/roman.py",
            "--workspace",
            str(self.ws.root),
            "inspect",
            run_id,
        ]
        offset = 0
        while True:
            page = self.ws.detail(run_id, offset=offset, limit=100000)
            for k in ("counts", "warnings", "revision", "error", "data_kind"):
                field[k] = page[k]
            field["partial"] |= bool(page["counts"]["failed"])
            context = {k: field[k] for k in _CONTEXT}
            for row in page["results"]:
                rid = row["id"]
                yield {
                    **context,
                    **{k: row.get(k) for k in _SIGNAL},
                    "decision": row["review"]["decision"],
                    "result_id": rid,
                    "result_key": f"{run_id}/{rid}",
                    "inspect": shlex.join([*command, rid]),
                }
            offset += len(page["results"])
            if offset >= page["total_results"] or not page["results"]:
                break

    def report(self):
        fields, signals = [], []
        for key, row in self.fields.items():
            status = self.current(row)
            field = {
                **row,
                "campaign_id": self.plan.id,
                "program": self.plan.program,
                "band": self.plan.band,
                "product": self.plan.product,
                "status": status,
                "partial": row["coverage"] != "complete"
                or status not in {"ready", "complete"},
                "exposure_limit": self.plan.max_exposures,
                "source_limit": self.plan.max_sources,
                "roster_size": self.items[key]["roster"].get("count"),
                "key": key,
            }
            if row.get("run_id") and not row.get("inventory_error"):
                signals.extend(self.results(field))
            fields.append(field)
        signals.sort(
            key=lambda row: (
                row["kind"],
                -(row["snr"] or 0),
                row["field"],
                row["detector"],
                row["source_id"],
            )
        )
        summary = {
            k: self.state[k]
            for k in ("id", "plan_sha256", "inventory_utc", "origin", "cost")
        }
        summary.update(
            fields=fields,
            signal_count=len(signals),
            reported_utc=utc_string(),
            ledger_json=str(self.root / "triage.json"),
            ledger_csv=str(self.root / "triage.csv"),
        )
        save(self.root / "triage.json", {**summary, "signals": signals}, sync=True)
        _csv(self.root / "triage.csv", fields, signals)
        return summary

    def run(self):
        with lock(self.root / ".lock", wait=False) as acquired:
            if not acquired:
                raise ValueError("This campaign is already in use.")
            self.load()
            action = self.args.action
            if not self.fields or action == "refresh":
                self.inventory()
            if action != "report":
                self.prepare()
            if action in {"execute", "resume"}:
                required = self.state["cost"]["transfer_bytes"]
                if required > self.args.max_bytes:
                    self.report()
                    raise ValueError(
                        f"Need {required} product bytes. The cap is {self.args.max_bytes}. No downloads started."
                    )
                try:
                    self.search()
                except KeyboardInterrupt:
                    self.report()
                    raise
            return self.report()


def _csv(path, fields, signals):
    columns = [
        "row_type",
        *_CONTEXT,
        "products",
        "missing_products",
        "result_id",
        "result_key",
        "decision",
        *_SIGNAL,
        "inspect",
        "error",
    ]
    with temporary(path, sync=True) as stream:
        text = io.TextIOWrapper(stream, encoding="utf-8", newline="")
        writer = csv.DictWriter(text, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for kind, rows in (("field", fields), ("signal", signals)):
            for row in rows:
                entry = {
                    **row,
                    "row_type": kind,
                    "error": row.get("inventory_error")
                    or row.get("processing_error")
                    or row.get("error"),
                    "flags": " | ".join(row.get("flags", [])),
                }
                writer.writerow(
                    {
                        k: (
                            "'" + v
                            if isinstance(v, str)
                            and v.lstrip().startswith(("=", "+", "-", "@"))
                            else v
                        )
                        for k, v in entry.items()
                    }
                )
        text.flush()
        text.detach()


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="roman-campaign",
        allow_abbrev=False,
        description="Inventory a local Roman plan. Product downloads require explicit execution and a byte cap.",
    )
    parser.add_argument("plan", type=Path)
    parser.add_argument("--workspace", type=Path, default=Path("runtime/roman"))
    parser.add_argument(
        "--cache", type=Path, help="Shared product cache, saved on first inventory."
    )
    parser.add_argument(
        "--inventory-dir",
        type=Path,
        help="Use saved FIELD.DETECTOR.json inventories instead of querying MAST.",
    )
    actions = parser.add_mutually_exclusive_group()
    for action, help_text in (
        ("execute", "Run pending fields from the frozen inventory."),
        ("resume", "Also resume failed or paused fields."),
        ("refresh", "Re-query inventory without executing."),
        ("report", "Rebuild triage exports without archive requests."),
    ):
        actions.add_argument(
            "--" + action,
            dest="action",
            action="store_const",
            const=action,
            help=help_text,
        )
    parser.set_defaults(action="inventory")
    parser.add_argument(
        "--max-bytes",
        type=int,
        help="Maximum science product payload in this pass. Use 0 for offline execution.",
    )
    parser.add_argument(
        "--bytes-per-second",
        type=int,
        help="Optional assumed throughput for an estimate.",
    )
    parser.add_argument(
        "--progress",
        action="store_true",
        help="Print JSON progress messages on stderr.",
    )
    args = parser.parse_args(argv)
    if args.action in {"execute", "resume"}:
        if args.max_bytes is None or args.max_bytes < 0 or args.inventory_dir:
            parser.error(
                "Execution needs --max-bytes N >= 0 and uses only the saved inventory."
            )
    elif args.max_bytes is not None:
        parser.error("--max-bytes requires --execute or --resume.")
    if args.action == "report" and (args.inventory_dir or args.bytes_per_second):
        parser.error("Reporting uses the saved inventory and cost estimate.")
    if args.bytes_per_second is not None and args.bytes_per_second <= 0:
        parser.error("--bytes-per-second must be positive.")
    try:
        with redirect_stdout(sys.stderr):
            summary = Campaign(args).run()
        print(json.dumps(summary, allow_nan=False))
        return int(any(f["status"] == "failed" for f in summary["fields"]))
    except KeyboardInterrupt:
        print(
            json.dumps(
                {
                    "error": "Interrupted. Use --report to check progress before resuming."
                }
            ),
            file=sys.stderr,
        )
        return 130
    except _ERRORS as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
