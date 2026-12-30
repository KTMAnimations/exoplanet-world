"""A private workspace of restartable searches and versioned science products.

The project path, never an input CSV value, determines the owner. A worker
publishes an immutable revision and keeps prior result links valid. Reviewer
decisions and additional measurements are separate from the frozen search.
"""

from __future__ import annotations

import datetime as dt
import io
import os
import stat
import zipfile
from pathlib import Path
from uuid import uuid4

from .config import VERSION, parse, utc_string, utc_time
from .files import (
    RUN_ID,
    digest,
    encoded,
    ledger,
    lock,
    optional,
    read,
    revision_dir,
    save,
    temporary,
)

FILTERS = {
    "signals",
    "all",
    "transit",
    "lensing",
    "rising",
    "anomaly",
    "counterpart",
    "check_field",
    "inconclusive",
    "unreviewed",
    "follow_up",
    "uncertain",
    "rejected",
}
DECISIONS = {"unreviewed", "follow_up", "uncertain", "rejected"}
NON_SIGNALS = {"no_signal", "failed"}
ACTIONS = {
    "pause": {"queued", "running", "waiting"},
    "resume": {"paused", "cancelled", "failed"},
    "cancel": {"queued", "running", "waiting", "paused"},
    "refresh": {"complete", "waiting", "failed"},
}
COUNTS = dict.fromkeys(
    ("exposures", "sources", "searched", "signals", "flagged", "reviewed", "failed"), 0
)


def matches(row: dict, group: str, q: str) -> bool:
    if q and q not in row["source_id"].casefold():
        return False
    kind = row["kind"]
    if group == "all":
        return True
    if group == "transit":
        return kind in {"transit", "single_dip"}
    if group == "lensing":
        return kind in {"microlensing", "short_lens"}
    if group in {"rising", "anomaly", "counterpart", "check_field", "inconclusive"}:
        return row.get("disposition") == group
    if group == "unreviewed" and kind in NON_SIGNALS:
        return False
    if group in DECISIONS:
        return row["review"]["decision"] == group
    return kind not in NON_SIGNALS


class Conflict(RuntimeError):
    """A run or result is busy or an action cannot apply to its current state."""


def public(state: dict) -> dict:
    return {k: v for k, v in state.items() if not k.startswith("_")}


def store_state(path: Path, state: dict, *, sync: bool = False) -> dict:
    state["updated_at"] = utc_string()
    save(path / "state.json", state, sync=sync)
    return public(state)


def pending(state: dict) -> bool:
    return state["state"] in {"queued", "running"} or bool(
        state["watch"]
        and state["state"] in {"waiting", "complete"}
        and state["next_check"]
        and utc_time(state["next_check"]) <= dt.datetime.now(dt.timezone.utc)
    )


def _run_member(bundle: zipfile.ZipFile, name: str, contents: bytes | Path) -> None:
    """Write an owner-only ledger member independent of host and file metadata."""
    entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    entry.create_system = 3  # Unix permission bits on every platform.
    entry.external_attr = (stat.S_IFREG | 0o600) << 16
    entry.compress_type = zipfile.ZIP_DEFLATED
    if isinstance(contents, bytes):
        bundle.writestr(entry, contents)
        return
    with contents.open("rb") as source:
        # Use the opened file's size for ZIP64 and stop at this boundary
        # even if a concurrent reviewer appends to the history log.
        remaining = entry.file_size = os.fstat(source.fileno()).st_size
        with bundle.open(entry, "w") as target:
            while remaining:
                chunk = source.read(min(remaining, 128 * 1024))
                if not chunk:
                    raise OSError(f"{name} was truncated during export.")
                target.write(chunk)
                remaining -= len(chunk)


class Workspace:
    def __init__(self, root: Path, *, hosted: bool = False):
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.hosted = hosted

    def path(self, run_id: str) -> Path:
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise FileNotFoundError("Unknown Roman run.")
        path = self.root / run_id
        if (
            not path.is_dir()
            or path.is_symlink()
            or not (path / "state.json").is_file()
        ):
            raise FileNotFoundError("Unknown Roman run.")
        return path

    def _check_limits(self, *, watch: bool, current: str | None = None):
        if not self.hosted:
            return
        from ..storage import require_space

        require_space(self.root, 256 * 1024**2)
        others = [run for run in self.list_runs() if run["id"] != current]
        if sum(run["state"] in {"queued", "running"} for run in others) >= 3:
            raise Conflict("Let one of your three active searches finish first.")
        if (
            watch
            and sum(
                run["watch"] and run["state"] not in {"paused", "cancelled", "failed"}
                for run in others
            )
            >= 2
        ):
            raise Conflict("Pause or stop a watch before starting another.")

    def create(
        self,
        config: dict,
        *,
        local: dict | None = None,
        _release: bool = False,
        _pair: dict | None = None,
        _target: dict | None = None,
        _refit: tuple[dict, dict] | None = None,
    ) -> dict:
        request, options, uploads, kind = parse(config, local, hosted=self.hosted)
        if _release and not (
            self.hosted
            and request["watch"]
            and kind == "science"
            and request.get("band") == "F146"
            and not uploads
            and not options
            and not (_pair or _target or _refit)
        ):
            raise ValueError("Expected a hosted F146 release watch.")
        run_id = str(uuid4())
        path = self.root / run_id
        with lock(self.root / ".create"):
            if _refit:
                source, frozen = _refit
                if not self.hosted or _pair or _target or request["watch"] or uploads:
                    raise ValueError(
                        "Exposure checks require an isolated hosted search."
                    )
                # A double click or a retried POST must not trigger a second
                # download. A saved check can be resumed after an interruption.
                for old in self.list_runs():
                    if old.get("field_refit") == source:
                        return old
            self._check_limits(watch=request["watch"])
            path.mkdir(mode=0o700)
            for filename, contents in uploads.items():
                with temporary(path / filename, sync=True) as fh:
                    fh.write(contents.encode("utf-8"))
            save(path / "config.json", request, sync=True)
            if _pair:
                save(path / "paired-request.json", _pair, sync=True)
                save(path / "roster.json", [_pair["source"]], sync=True)
            if _target:
                save(path / "target-origin.json", _target["origin"], sync=True)
                save(path / "roster.json", [_target["source"]], sync=True)
            if options:
                save(path / "local.json", options, sync=True)
            now = utc_string()
            state = {
                "id": run_id,
                "name": request["name"],
                "mode": request["mode"],
                "data_kind": kind,
                "state": "queued",
                "stage": "queued",
                "message": "Queued for analysis.",
                "progress": 0,
                "created_at": now,
                "updated_at": now,
                "error": None,
                "watch": request["watch"],
                "next_check": None,
                "revision": 0,
                "counts": COUNTS.copy(),
                "_version": VERSION,
                "_generation": 0,
                "_working": False,
                "_queued_at": now,
            }
            if _release:
                from .release_watch import INTERVAL

                state.update(release_product=request["product"], watch_seconds=INTERVAL)
            if _refit:
                save(path / "field-selection.json", frozen, sync=True)
                state["field_refit"] = source
                state["_refit_sha256"] = digest([request, frozen])
            return store_state(path, state, sync=True)

    def list_runs(self) -> list[dict]:
        runs = []
        for path in self.root.iterdir():
            if RUN_ID.fullmatch(path.name) and not path.is_symlink() and path.is_dir():
                saved = optional(path / "state.json")
                if saved:
                    runs.append(public(saved))
        return sorted(runs, key=lambda item: item["created_at"], reverse=True)

    def get(self, run_id: str) -> dict:
        return public(read(self.path(run_id) / "state.json"))

    def options(self, path: Path) -> dict:
        return {} if self.hosted else optional(path / "local.json", {})

    def action(self, run_id: str, action: str) -> dict:
        path = self.path(run_id)
        if action not in (*ACTIONS, "stop_watch"):
            raise ValueError("Unknown Roman run action.")
        with lock(self.root / ".create"), lock(path / ".state"):
            state = read(path / "state.json")
            if action == "stop_watch":
                if not state["watch"]:
                    raise Conflict("This search has no active watch.")
                state.update(watch=False, next_check=None)
                if state["state"] in {"complete", "waiting"}:
                    state.update(
                        message="Watch stopped. Refresh to query the archive again."
                    )
                return store_state(path, state, sync=True)
            if state["state"] not in ACTIONS[action]:
                raise Conflict("That action does not apply to the current run state.")
            if action == "refresh" and state.get("field_refit"):
                raise Conflict(
                    "Exposure checks keep a fixed selection. Refresh the original search."
                )
            if action == "refresh" and state["mode"] not in {
                "archive",
                "commissioning",
            }:
                raise Conflict("Only archive selections can be refreshed.")
            if action in {"resume", "refresh"}:
                self._check_limits(watch=state["watch"], current=run_id)
                if action == "refresh":
                    state["_rediscover"] = True
                state.update(
                    state="queued",
                    stage="queued",
                    message="Queued for analysis.",
                    error=None,
                    _queued_at=utc_string(),
                )
            elif action == "pause":
                state.update(
                    state="paused",
                    stage="paused",
                    message="Paused. Completed measurements are saved.",
                )
            else:
                state.update(
                    state="cancelled",
                    stage="cancelled",
                    message="Cancelled. Completed measurements are saved.",
                    watch=False,
                )
            # A quick resume cannot accidentally revive work from an old process.
            state["_generation"] += 1
            state["next_check"] = None
            return store_state(path, state, sync=True)

    def detail(
        self,
        run_id: str,
        *,
        filter: str = "signals",
        offset: int = 0,
        limit: int = 50,
        q: str = "",
        revision: int | None = None,
    ) -> dict:
        if (
            filter not in FILTERS
            or type(offset) is not int
            or offset < 0
            or type(limit) is not int
            or not 1 <= limit <= (200 if self.hosted else 100000)
            or not isinstance(q, str)
            or len(q) > 128
        ):
            raise ValueError("Invalid result filter, source query or page size.")
        path = self.path(run_id)
        run = self.get(run_id)
        latest = run["revision"]
        if revision is not None:
            if type(revision) is not int or not 1 <= revision <= latest:
                raise FileNotFoundError("Unknown revision.")
            if revision != latest:
                run = read(revision_dir(path, revision) / "completed.json")
                run["watch"] = False
                run["next_check"] = None
        run["latest_revision"] = latest
        if run.get("release_product") and latest == run["revision"]:
            run["last_archive_check"] = optional(path / "poll.json", {}).get(
                "checked_utc"
            )
        paired = optional(path / "paired-request.json")
        if paired:
            run["image_check"] = {k: paired[k] for k in ("run_id", "result_id")}
        if target := optional(path / "target-origin.json"):
            run["target_origin"] = target
        rows = []
        warnings = (
            optional(path / "poll.json", {}).get("warnings", [])
            if run["revision"] == latest
            else []
        )
        if run["revision"]:
            rev = revision_dir(path, run["revision"])
            if inventory := optional(rev / "inventory-summary.json"):
                run["inventory"] = inventory
            if coverage := optional(rev / "coverage.json"):
                run["coverage"] = coverage
            key = q.strip().casefold()
            rows = [r for r in ledger(rev) if matches(r, filter, key)]
            if run.get("release_product") and filter == "signals":
                from .release_watch import review_order

                rows.sort(key=review_order)
            warnings = warnings + optional(rev / "warnings.json", [])
            if run["mode"] == "benchmark":
                metrics = optional(rev / "benchmark-summary.json")
                if metrics:
                    run["benchmark"] = metrics
        return {
            **run,
            "config": read(path / "config.json"),
            "warnings": list(dict.fromkeys(warnings)),
            "results": rows[offset : offset + limit],
            "total_results": len(rows),
        }

    def result(self, run_id: str, result_id: str) -> dict:
        from .review import detail

        return detail(self.path(run_id), result_id)

    def update_result(
        self, run_id: str, result_id: str, payload: dict, *, progress=None
    ) -> dict:
        from .review import update

        return update(self, self.path(run_id), result_id, payload, progress=progress)

    def plot(self, run_id: str, result_id: str, kind: str = "overview") -> bytes:
        from .review import artifact

        return artifact(self.path(run_id), result_id, kind)

    def export(
        self, run_id: str, result_id: str | None = None, *, revision: int | None = None
    ) -> bytes:
        if result_id is not None:
            if revision is not None:
                raise ValueError("The result ID already identifies its revision.")
            from .review import artifact

            return artifact(self.path(run_id), result_id, None)
        path = self.path(run_id)
        run = self.get(run_id)
        latest = run["revision"]
        if revision is not None:
            if type(revision) is not int or not 1 <= revision <= latest:
                raise FileNotFoundError("Unknown revision.")
            if revision != latest:
                run = read(revision_dir(path, revision) / "completed.json")
        # Keep a fixed member order for byte-identical exports of the same data.
        # JSON preserves exact source IDs, leading zeroes and signed residuals.
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            _run_member(bundle, "run.json", encoded(run))
            _run_member(bundle, "config.json", path / "config.json")
            if (path / "target-origin.json").is_file():
                _run_member(bundle, "target-origin.json", path / "target-origin.json")
            if run["revision"] == latest and (path / "poll.json").exists():
                _run_member(bundle, "poll.json", path / "poll.json")
            if run["revision"]:
                rev = revision_dir(path, run["revision"])
                _run_member(bundle, "results.json", encoded(ledger(rev)))
                manifest = optional(rev / "manifest.json")
                if manifest:
                    roster = optional(path / "roster.json")
                    state = optional(rev / "completed.json", {})
                    if (
                        roster
                        and manifest.get("products")
                        and state.get("state") in {"complete", "waiting"}
                    ):
                        provenance = read(rev / "provenance.json")
                        opts = self.options(path)
                        # Include the frozen extraction inputs in the owner's
                        # full run export only. A single-target evidence bundle
                        # should not disclose the owner's whole source list.
                        recipe = {
                            "roster": roster,
                            "comparisons": provenance.get("comparisons"),
                            "comparison_fields": provenance.get("ingestion", {}).get(
                                "comparison_fields"
                            ),
                            "psf_sha256": provenance.get("psf_sha256"),
                            "max_sources": read(path / "config.json")["max_sources"],
                            "transit": opts.get("transit", {}),
                            "lensing": opts.get("lensing", {}),
                        }
                        manifest["replay"] = {**recipe, "sha256": digest(recipe)}
                    _run_member(bundle, "manifest.json", encoded(manifest))
                for filename in (
                    "provenance.json",
                    "warnings.json",
                    "benchmark.json",
                    "trials.csv",
                    "reviews.json",
                    "review-history.jsonl",
                    "predictions.json",
                    "field.json",
                    "coverage.json",
                    "paired.json",
                    "sources.json",
                ):
                    if (rev / filename).is_file():
                        _run_member(bundle, filename, rev / filename)
        return stream.getvalue()
