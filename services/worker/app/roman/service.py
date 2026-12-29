"""Bounded, restartable Roman service using the existing worker lifespan.

Durable state is the queue. One low-priority subprocess runs an extraction
or survey at a time. A second lane serves explicit reviewer requests so that
long archive transfers cannot starve interactive work.
"""

from __future__ import annotations

import logging
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from threading import Event

from .. import drain
from .config import utc_string
from .files import RESULT_ID, RUN_ID, lock, optional, read, record, save
from .workspace import Conflict, Workspace, pending, store_state

logger = logging.getLogger(__name__)
ACTIVE = {"queued", "running"}


def _workspaces(root):
    if not root.exists():
        return
    for path in root.iterdir():
        if RUN_ID.fullmatch(path.name) and path.is_dir() and not path.is_symlink():
            yield path


def _activities(path):
    for item in (path / "activities").glob("*.json"):
        if RESULT_ID.fullmatch(item.stem):
            state = optional(item)
            if state and state["state"] in ACTIVE:
                yield item, state


def enqueue(ws, run_id, rid, payload):
    action = payload.get("action")
    permitted = {"action", "anomaly_epoch"} if action == "fit" else {"action"}
    if set(payload) - permitted or action not in (
        "fit",
        "catalogs",
        "calibrate",
        "historical",
        "ogle",
        "refine",
    ):
        raise ValueError("Unsupported Roman operation.")
    path = ws.path(run_id)
    rev, source, row = record(path, rid)
    if not row["signal"]:
        raise ValueError("A detected signal is required.")
    extra = optional(rev / "supplements" / (rid + ".json"), {})
    if action == "refine" and (
        row["summary"]["kind"] != "transit"
        or (extra.get("follow_up") or {}).get("status") != "measured"
    ):
        raise ValueError("A saved prediction test on a later transit is required.")
    if action == "historical" and not extra.get("catalogs"):
        raise ValueError(
            "Check for catalog counterparts before retrieving historical measurements."
        )
    if action == "ogle":
        from .ogle import candidate

        if not candidate(extra.get("catalogs"), row["signal"]):
            raise ValueError(
                "Check catalogs for one nearby OGLE eclipsing binary with a published ephemeris first."
            )
    if "anomaly_epoch" in payload:
        value = payload["anomaly_epoch"]
        if (
            type(value) not in (float, int)
            or not math.isfinite(value)
            or not any(
                feature.get("epoch") == value
                for feature in (extra.get("fit") or row["signal"]).get("anomalies", [])
            )
        ):
            raise ValueError("Select an observed anomaly from this event.")
    if action == "calibrate" and row["summary"]["kind"] != "transit":
        raise ValueError("Select a periodic transit for the shuffle test.")
    if action == "fit" and row["summary"]["kind"] not in {"microlensing", "short_lens"}:
        raise ValueError("Select a lensing event for a targeted fit.")
    if action in {"catalogs", "historical", "ogle"} and (
        source["source"]["ra_deg"] is None or ws.get(run_id)["data_kind"] == "synthetic"
    ):
        raise ValueError(
            "Sky coordinates and observational data are required for catalog checks."
        )
    with lock(ws.root / ".create"):
        task = path / "activities" / f"{rid}.json"
        current = optional(task, {})
        if current.get("state") in ACTIVE:
            raise Conflict("This result already has a pending analysis.")
        if sum(1 for folder in _workspaces(ws.root) for _ in _activities(folder)) >= 6:
            raise Conflict("Wait for one of your pending analyses to finish.")
        save(
            task,
            {
                "action": action,
                "options": {k: v for k, v in payload.items() if k != "action"},
                "state": "queued",
                "error": None,
                "updated_at": utc_string(),
            },
            sync=True,
        )
    return ws.result(run_id, rid)


def work(root: Path, priority: bool = False):
    """Active orphaned jobs sort first and can be reclaimed after a restart."""
    choices = []
    for owner in _workspaces(root):
        for path in _workspaces(owner):
            if priority:
                for item, state in _activities(path):
                    choices.append((state["updated_at"], path, item.stem))
            else:
                state = optional(path / "state.json")
                if state and pending(state):
                    choices.append(
                        (
                            state.get("next_check")
                            or state.get("_queued_at", state["updated_at"]),
                            path,
                            "",
                        )
                    )
    return min(choices) if choices else None


def _fail(path, rid, error):
    if rid:
        with lock(path.parent / ".create"):
            task = path / "activities" / f"{rid}.json"
            current = optional(task, {})
            if current.get("state") in ACTIVE:
                save(
                    task,
                    {
                        **current,
                        "state": "failed",
                        "error": error,
                        "updated_at": utc_string(),
                    },
                    sync=True,
                )
    else:
        with lock(path / ".state"):
            current = read(path / "state.json")
            if current["state"] in ACTIVE:
                current.update(
                    state="failed",
                    stage="failed",
                    error=error,
                    message="Search interrupted. Resume to use the saved measurements.",
                    next_check=None,
                )
                store_state(path, current, sync=True)


def run_one(path, rid):
    from .pipeline import execute, safe_error

    ws = Workspace(path.parent, hosted=True)
    if ws.path(path.name) != path:
        raise ValueError("Unexpected Roman workspace.")
    if not rid:
        execute(ws, path.name)
        return
    if not RESULT_ID.fullmatch(rid):
        raise ValueError("Unknown Roman result.")
    task = path / "activities" / f"{rid}.json"
    with lock(task.with_suffix(".lock"), wait=False) as locked:
        if not locked:
            return
        current = read(task)
        if current["state"] not in ACTIVE:
            return
        save(task, {**current, "state": "running", "updated_at": utc_string()})
        try:
            ws.update_result(
                path.name,
                rid,
                {"action": current["action"], **current.get("options", {})},
            )
        except Exception as exc:
            logger.exception("Additional Roman analysis failed")
            _fail(path, rid, safe_error(exc, True))
        else:
            save(
                task,
                {
                    **current,
                    "state": "complete",
                    "updated_at": utc_string(),
                    "error": None,
                },
                sync=True,
            )


def _spawn(path, rid):
    # Never pass uploaded text, shell arguments or arbitrary paths from a
    # request to the process. Only canonical workspace and result IDs.
    env = {
        **os.environ,
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "VECLIB_MAXIMUM_THREADS": "1",
        "MPLBACKEND": "Agg",
    }
    return subprocess.Popen(
        [sys.executable, "-m", "app.roman.service", str(path), rid],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        stdin=subprocess.DEVNULL,
    )


def _stop(child):
    if child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=6)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def serve(
    work_root: Path, stop: Event, busy=lambda: False, *, priority=False, period=2.0
):
    """Hold a per-lane process lock even when there are multiple web workers."""
    root = work_root.resolve() / ".roman"
    while not stop.is_set():
        try:
            if (
                root.is_dir()
                and not drain.draining(work_root)
                and (priority or not busy())
            ):
                with lock(
                    root / (".review-worker" if priority else ".survey-worker"),
                    wait=False,
                ) as acquired:
                    selected = work(root, priority) if acquired else None
                    if selected:
                        _, path, rid = selected
                        child = _spawn(path, rid)
                        started = time.monotonic()
                        try:
                            while child.poll() is None and not stop.wait(
                                min(period, 1.0)
                            ):
                                if drain.draining(work_root):
                                    break
                                if rid and time.monotonic() - started > 900:
                                    _stop(child)
                                    _fail(
                                        path,
                                        rid,
                                        "This follow-up exceeded 15 minutes. Use a smaller data set or the local CLI.",
                                    )
                                    break
                        finally:
                            _stop(child)
                        if (
                            child.returncode
                            and not stop.is_set()
                            and not drain.draining(work_root)
                        ):
                            _fail(
                                path,
                                rid,
                                "The analysis process stopped. Review the input and retry.",
                            )
        except Exception:
            logger.exception("Roman scheduler error")
        stop.wait(period)


if __name__ == "__main__":
    os.nice(8)
    run_one(Path(sys.argv[1]), sys.argv[2])
