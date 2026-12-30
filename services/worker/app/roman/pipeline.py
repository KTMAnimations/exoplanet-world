"""Roman run coordinator, shared by the web worker and the research CLI."""

from __future__ import annotations

import datetime as dt
import importlib.metadata
import logging
import os
import time
from pathlib import Path

from . import acquisition, analysis
from .config import UTC, VERSION, utc_string
from .files import (
    digest,
    file_sha,
    load_curve,
    lock,
    optional,
    read,
    revision_dir,
    save,
    save_curve,
    source_key,
    source_path,
)
from .models import json_safe
from .workspace import COUNTS, Workspace, pending, public, store_state

logger = logging.getLogger(__name__)


class Interrupted(Exception):
    """Pause, cancel or restart requested."""


def version_info():
    versions = {}
    for key in (
        "numpy",
        "astropy",
        "scipy",
        "pyarrow",
        "asdf",
        "gwcs",
        "roman-datamodels",
        "rad",
        "batman-package",
        "VBMicrolensing",
    ):
        try:
            versions[key] = importlib.metadata.version(key)
        except importlib.metadata.PackageNotFoundError:
            versions[key] = "unavailable"
    return {
        "version": VERSION,
        "modules": versions,
        "source_sha256": {
            p.name: file_sha(p) for p in sorted(Path(__file__).parent.glob("*.py"))
        },
    }


def safe_error(exc, hosted: bool) -> str:
    from ..storage import StorageFullError

    if hosted and not isinstance(
        exc, (ValueError, acquisition.archive.ArchiveError, StorageFullError)
    ):
        return "Processing failed. Retained measurements can be resumed after the worker issue is resolved."
    message = str(exc)
    if hosted and (
        "/work/" in message
        or "/opt/" in message
        or "/tmp/" in message
        or "http:" in message
        or "https:" in message
    ):
        return "The input or archive response could not be processed. Check the data format and try again."
    return " ".join(message.split())[:512] or type(exc).__name__


class Campaign:
    def __init__(self, ws: Workspace, path: Path, state: dict, progress):
        self.workspace = ws
        self.hosted = ws.hosted
        self.path = path
        self.cfg = read(path / "config.json")
        self.local = ws.options(path)
        self.state = state
        self.generation = state["_generation"]
        self.report = progress
        self.rev: Path | None = None
        self.manifest = {}
        self.provenance = {}
        self.warnings = []
        self.measurements = []
        self.percent = 0
        self.last_report = 0.0
        self.last_check = 0.0
        self.next_storage_check = 0.0

    def _active(self, state):
        if state["_generation"] != self.generation or state["state"] != "running":
            raise Interrupted

    def check(self):
        now = time.monotonic()
        if now - self.last_check < 0.15:
            return
        self.last_check = now
        self._active(read(self.path / "state.json"))
        if self.hosted:
            from ..drain import draining

            if draining(self.path.parents[2]):
                raise Interrupted

    def check_space(self, extra=0):
        self.check()
        if not self.hosted:
            return
        from ..storage import StorageFullError, require_space

        require_space(self.path, extra + 1024**3)
        now = time.monotonic()
        if now < self.next_storage_check:
            return
        self.next_storage_check = now + 15.0
        # Pause before any one run can consume the whole worker volume.
        total = 0
        for root, _, files in os.walk(self.path, followlinks=False):
            for f in files:
                try:
                    total += os.stat(
                        os.path.join(root, f), follow_symlinks=False
                    ).st_size
                except FileNotFoundError:
                    continue
            if total + extra > 4 * 1024**3:
                raise StorageFullError(
                    "Hosted run reached 4 GiB. Use a smaller selection or continue in the local CLI. Saved evidence is retained."
                )

    def update(self, **values):
        with lock(self.path / ".state"):
            current = read(self.path / "state.json")
            self._active(current)
            current.update(values)
            visible = store_state(self.path, current)
            self.state = current
        if self.report:
            self.report(visible)

    def progress(self, stage, message, percent, *, counts=None):
        self.check()
        pct = max(self.percent, min(int(percent), 99))
        now = time.monotonic()
        if (
            pct == self.percent
            and now - self.last_report < 0.45
            and stage == self.state["stage"]
            and counts is None
        ):
            return
        self.percent = pct
        self.last_report = now
        self.update(
            stage=stage,
            progress=pct,
            message=str(message)[:512],
            **({"counts": counts} if counts else {}),
        )

    def warn(self, message):
        if message and message not in self.warnings:
            self.warnings.append(str(message))
            if self.rev:
                save(self.rev / "warnings.json", self.warnings)

    def prepare(self):
        self.check_space()
        revision = self.state["revision"]
        working = self.state["_working"]
        prior = revision_dir(self.path, revision) if revision else None
        previous = read(prior / "manifest.json") if revision else None
        software = version_info()
        if working and not self.state.get("_rediscover"):
            self.manifest = previous
        else:
            self.manifest = acquisition.manifest(self)
        if "products" in self.manifest and not self.manifest["products"]:
            if working:
                raise acquisition.archive.ArchiveError(
                    "The previously selected products are temporarily unavailable. Retained measurements are unchanged."
                )
            self.finish("No public products match this selection yet.", empty=True)
            return False
        if revision:
            same = self.manifest["fingerprint"] == previous["fingerprint"]
            if same and not working:
                self.finish("No new or revised products since the last search.")
                return False
            if working:
                provenance = read(prior / "provenance.json")
                if same and software == provenance["software"]:
                    # Keep byte pins and all checkpoints on an ordinary restart.
                    self.rev = prior
                    self.manifest = previous
                    self.provenance = provenance
                    self.warnings = optional(prior / "warnings.json", [])
                    self.provenance.setdefault("resumed_at", []).append(utc_string())
                    save(prior / "provenance.json", self.provenance, sync=True)
                    self.update(_rediscover=False)
                    return True
                # Never replace the measurements behind a result URL. If MAST
                # or the analysis software changed mid-run, start a new ledger.
                reason = (
                    "Archive selection changed"
                    if not same
                    else "Analysis software changed"
                )
                archived = public(self.state)
                archived.update(
                    state="failed",
                    stage="incomplete",
                    next_check=None,
                    watch=False,
                    message=f"{reason} during processing. This revision is incomplete.",
                )
                save(prior / "completed.json", archived, sync=True)
                self.warn(
                    f"{reason}. Revision {revision} was retained as an incomplete search."
                )
        revision += 1
        self.rev = revision_dir(self.path, revision)
        self.rev.mkdir(exist_ok=True)
        self.provenance = {
            "software": software,
            "created_at": utc_string(),
            "data_kind": self.state["data_kind"],
            "configuration_sha256": digest(self.cfg),
            "selection": self.manifest["fingerprint"],
            "audit": self.manifest.get("audit"),
            "input_columns": self.local.get("mapping", {}),
            "input_defaults": self.local.get("defaults", {}),
        }
        if self.cfg.get("product") == "image":
            self.provenance["image_algorithm"] = digest(
                {
                    k: v
                    for k, v in software["source_sha256"].items()
                    if k.startswith(("photometry", "wfi", "models", "acquisition"))
                }
            )
        for name in ("curves", "sources"):
            location = Path(self.local.get(name, self.path / (name + ".csv")))
            if location.exists():
                self.provenance[name + "_input_sha256"] = file_sha(location)
        for warning in optional(self.path / "poll.json", {}).get("warnings", []):
            self.warn(warning)
        if self.manifest.get("inventory"):
            save(self.rev / "inventory-summary.json", self.manifest["inventory"])
        if self.warnings:
            save(self.rev / "warnings.json", self.warnings)
        save(self.rev / "manifest.json", self.manifest, sync=True)
        save(self.rev / "provenance.json", self.provenance, sync=True)
        self.update(
            revision=revision,
            _working=True,
            _rediscover=False,
            _mismatches=0,
            counts={
                **COUNTS,
                "exposures": len(
                    self.manifest.get("products", self.manifest.get("images", []))
                ),
            },
        )
        return True

    def inputs(self) -> tuple[list[str], int]:
        """Commit the full curve inventory before launching any blind search."""
        inventory = self.rev / "inventory.json"
        if inventory.exists():
            cached = read(inventory)
            self.measurements = [
                self.path / "measurements" / name for name in cached["measurements"]
            ]
            return cached["keys"], cached["exposures"]
        for name in ("curves", "sources"):
            expected = self.provenance.get(name + "_input_sha256")
            if (
                expected
                and file_sha(Path(self.local.get(name, self.path / (name + ".csv"))))
                != expected
            ):
                raise ValueError(
                    "The local input changed during analysis. Create a new run for the new data."
                )
        keys = []
        roster = {}
        from .coverage import summarize

        max_epochs = insufficient = 0

        def staged():
            nonlocal max_epochs, insufficient
            for curve in acquisition.curves(self):
                self.check()
                key = source_key(curve.source_id)
                if key in roster:
                    raise ValueError(
                        "Repeated or ambiguous source identity in the input."
                    )
                roster[key] = curve.source
                base = source_path(self.rev, key)
                save_curve(base.with_suffix(".npz"), curve)
                keys.append(key)
                max_epochs = max(max_epochs, len(curve.time))
                if curve.valid.sum() < 12:
                    insufficient += 1
                if len(keys) % 100 == 0:
                    self.check_space()
                yield curve

        # Coverage and search consume the same immutable inputs. Stream the
        # former during staging so a large archive need not be read twice.
        coverage = summarize(staged(), cancel=self.check)
        if not keys and (
            self.cfg["mode"] != "benchmark"
            or self.local.get("curves")
            or (self.path / "curves.csv").exists()
        ):
            raise ValueError("No source measurements could be constructed.")
        exposures = (
            len(self.manifest.get("products", self.manifest.get("images", [])))
            or max_epochs
        )
        if keys:
            save(self.rev / "coverage.json", coverage)
            if insufficient:
                self.warn(
                    f"{insufficient:,} of {len(keys):,} sources have fewer than 12 usable measurements. Check sampling and quality masks."
                )
            self.provenance["coverage"] = {
                "measurements": coverage["measurements"],
                "valid_measurements": coverage["valid_measurements"],
                "sources": len(keys),
                "fewer_than_12": insufficient,
                "maximum_epochs_per_source": max_epochs,
            }
        save(self.rev / "sources.json", list(roster.values()))
        save(self.rev / "provenance.json", self.provenance)
        save(
            inventory,
            {
                "keys": keys,
                "measurements": [p.name for p in self.measurements],
                "exposures": exposures,
            },
            sync=True,
        )
        return keys, exposures

    def benchmark(self, keys, configs):
        from .benchmark import BenchmarkConfig, run_benchmark

        cfg = self.cfg
        curves = [
            load_curve(source_path(self.rev, key).with_suffix(".npz")) for key in keys
        ]
        index = 0

        def step(message):
            nonlocal index
            index += 1
            self.progress(
                "benchmark",
                message,
                50 + int(47 * min(index, cfg["trials"]) / cfg["trials"]),
            )

        outcome = run_benchmark(
            curves,
            config=BenchmarkConfig(
                seed=cfg["seed"],
                trials=cfg["trials"],
                include_pixels=cfg["include_pixels"],
            ),
            transit_config=configs[0],
            lens_config=configs[1],
            progress=step,
            cancel=self.check,
            csv_path=self.rev / "trials.csv",
        )
        save(self.rev / "benchmark.json", outcome)
        metrics = {
            k: v
            for k, v in outcome["summary"].items()
            if isinstance(v, dict) and {"count", "total", "rate", "ci95"}.issubset(v)
        }
        save(
            self.rev / "benchmark-summary.json",
            {"summary": metrics, "limitations": outcome.get("limitations", [])},
        )
        stats = outcome["summary"]
        if stats.get("unavailable"):
            self.warn(
                f"{stats['unavailable']} planned injections were unavailable. Inspect the trial ledger before interpreting recovery."
            )
        self.finish(
            f"Completed {stats.get('completed', len(outcome['cases']))} of {cfg['trials']} injection and control trials."
        )

    def run(self):
        selection = None
        if self.state.get("field_refit") or self.state.get("_refit_sha256"):
            from . import field_refit

            selection = field_refit.bind(self)
        configs = analysis.settings(self.cfg, self.local)
        if not self.prepare():
            return
        self.provenance["search"] = {
            "transit": json_safe(configs[0]),
            "lensing": json_safe(configs[1]),
        }
        keys, exposures = self.inputs()
        if selection:
            field_refit.verify(self, selection)
        self.progress(
            "inputs",
            "Measurement inventory saved.",
            49,
            counts={**COUNTS, "exposures": exposures, "sources": len(keys)},
        )
        if self.cfg["mode"] == "benchmark":
            self.benchmark(keys, configs)
            return
        rows = analysis.search(self, keys, exposures, configs)
        if (
            self.measurements
            or self.cfg["catalog_checks"]
            or self.local.get("snapshots")
        ):
            from .review import enrich

            enrich(self, rows)
        pair = optional(self.path / "paired-request.json")
        if pair:
            from .image_check import finish_check

            self.progress(
                "vetting",
                "Comparing the frozen catalog signal with the measured images.",
                99,
            )
            finish_check(self, rows, pair)
        self.check_space()
        signals = self.state["counts"]["signals"]
        self.finish(
            f"Searched {len(keys):,} {'source' if len(keys) == 1 else 'sources'}. {signals:,} {'signal' if signals == 1 else 'signals'} for review."
        )

    def finish(self, message, *, empty=False):
        with lock(self.path / ".state"):
            current = read(self.path / "state.json")
            self._active(current)
            watch = current["watch"]
            current.update(
                state="waiting" if empty or watch else "complete",
                stage="waiting" if empty or watch else "complete",
                error=None,
                progress=0 if empty and not current["revision"] else 100,
                message=message,
                next_check=utc_string(
                    dt.datetime.now(UTC)
                    + dt.timedelta(seconds=current.get("watch_seconds", 3600))
                )
                if watch
                else None,
                _working=False,
                _rediscover=False,
                _retries=0,
                _mismatches=0,
            )
            if self.rev:
                reviews = optional(self.rev / "reviews.json", {})
                current["counts"]["reviewed"] = sum(
                    r["decision"] != "unreviewed" for r in reviews.values()
                )
                current["updated_at"] = utc_string()
                save(self.rev / "completed.json", public(current), sync=True)
            self.state = current
            visible = store_state(self.path, current, sync=True)
        if self.report:
            self.report(visible)


def execute(ws: Workspace, run_id: str, *, progress=None) -> dict:
    """Run one queued, interrupted or due campaign through a single search."""
    path = ws.path(run_id)
    with lock(path / ".run", wait=False) as acquired:
        if not acquired:
            return ws.get(run_id)
        with lock(path / ".state"):
            current = read(path / "state.json")
            if not pending(current):
                return public(current)
            current.update(
                state="running",
                stage="prepare",
                error=None,
                next_check=None,
                progress=0,
                message="Preparing the search.",
            )
            store_state(path, current, sync=True)
        job = Campaign(ws, path, current, progress)
        try:
            job.run()
        except Interrupted:
            with lock(path / ".state"):
                now = read(path / "state.json")
                if now["state"] == "running" and now["_generation"] == job.generation:
                    now.update(
                        state="queued",
                        stage="queued",
                        message="Waiting for the worker to restart.",
                        _queued_at=utc_string(),
                    )
                    store_state(path, now, sync=True)
        except Exception as exc:
            logger.exception("Roman run %s failed", run_id)
            with lock(path / ".state"):
                now = read(path / "state.json")
                if now["state"] == "running" and now["_generation"] == job.generation:
                    archive_error = isinstance(exc, acquisition.archive.ArchiveError)
                    retry = now["watch"] and archive_error
                    now["_retries"] = now.get("_retries", 0) + 1 if archive_error else 0
                    if (
                        isinstance(exc, acquisition.archive.RevisionChanged)
                        and now["_working"]
                    ):
                        now["_mismatches"] = now.get("_mismatches", 0) + 1
                        if now["_mismatches"] >= 3:
                            # Never silently unpin a byte identity if the archive
                            # keeps presenting the same metadata for new bytes.
                            retry = False
                    if archive_error and not job.local.get("manifest"):
                        # When the server replaces an exposure, looking up the
                        # old product repeatedly cannot repair this revision.
                        if (
                            isinstance(exc, acquisition.archive.RevisionChanged)
                            or now["_retries"] >= 2
                        ):
                            now["_rediscover"] = True
                    message = (
                        "Archive unavailable. The watch will retry."
                        if retry
                        else "Search stopped. Completed measurements are saved."
                    )
                    state = "waiting" if retry else "failed"
                    if now.get("_mismatches", 0) >= 3:
                        message = (
                            "Archive products still differ from their recorded versions. "
                            "Compare the saved manifest with a fresh inventory before resuming."
                        )
                    now.update(
                        state=state,
                        stage=state,
                        error=safe_error(exc, ws.hosted),
                        message=message,
                        next_check=utc_string(
                            dt.datetime.now(UTC)
                            + dt.timedelta(
                                minutes=min(60, 5 * 2 ** min(4, now["_retries"] - 1))
                            )
                        )
                        if retry
                        else None,
                    )
                    store_state(path, now, sync=True)
        return ws.get(run_id)
