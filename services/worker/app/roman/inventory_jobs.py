"""Short-lived, account-scoped metadata checks for large MAST inventories."""

from __future__ import annotations

import logging
import time
from threading import Thread
from uuid import uuid4

from . import acquisition
from .files import RUN_ID, digest, lock, optional, save
from .inventory import selection, summarize_products
from .mast_http import ArchiveError
from .workspace import Conflict

logger = logging.getLogger(__name__)
_LIMIT = 1800
_IDLE = 120


class _Stopped(Exception):
    pass


def _public(state):
    if state["status"] == "complete":
        return state["summary"]
    return {k: state[k] for k in ("request_id", "status", "message")}


def _worker(path, request_id, cfg, slots):
    """A disconnected browser releases its slot after the next request boundary."""
    deadline = time.monotonic() + _LIMIT

    def current():
        job = optional(path, {})
        if job.get("request_id") != request_id or job.get("status") != "running":
            raise _Stopped()
        return job

    def check():
        if time.monotonic() >= deadline:
            raise ArchiveError("Inventory limit reached.")
        if time.time() > current()["last_poll"] + _IDLE:
            raise _Stopped()

    def update(**values):
        with lock(path.with_suffix(".lock")):
            save(path, {**current(), **values, "updated": time.time()})

    try:
        try:

            def progress(msg):
                update(message=msg[:256])

            if "sky_origin" in cfg:
                from .targeted import sky_summary

                summary = sky_summary(cfg, cancel=check, progress=progress)
            else:
                items, audit = acquisition.discover_products(
                    cfg, cancel=check, progress=progress
                )
                summary = summarize_products(items, audit)
            check()
            update(status="complete", summary=summary)
        except ArchiveError:
            update(
                status="failed",
                message="MAST could not finish the inventory. Retry with a smaller selection.",
            )
        except _Stopped:
            raise
        except Exception:
            logger.exception("Roman inventory failed")
            update(status="failed", message="The availability check failed. Try again.")
    except _Stopped:
        pass
    finally:
        slots.release()


def _expired(state, now):
    # One slow MAST request can exceed the browser lease. Progress timestamps
    # never renew the lease. Polls cannot keep an orphan alive after restart.
    return (
        now - state["last_poll"] > _IDLE
        or now - state["updated"] > 240
        or now - state["started"] > _LIMIT
    )


def preview(ws, payload, slots):
    """Only the latest preview is saved. No observations or uploads are staged."""
    path = ws.root / ".inventory.json"
    if "request_id" in payload:
        key = payload.get("request_id")
        if (
            not isinstance(key, str)
            or not RUN_ID.fullmatch(key)
            or set(payload) - {"request_id", "cancel"}
            or type(payload.get("cancel", False)) is not bool
        ):
            raise ValueError("Invalid inventory check.")
        with lock(path.with_suffix(".lock")):
            item = optional(path, {})
            if item.get("request_id") != key:
                raise FileNotFoundError()
            if item["status"] == "running":
                now = time.time()
                if payload.get("cancel"):
                    item.update(
                        status="cancelled", message="Availability check stopped."
                    )
                elif _expired(item, now):
                    item.update(
                        status="failed",
                        message="Availability check expired. Check again.",
                    )
                else:
                    item["last_poll"] = now
                save(path, item)
            return _public(item)

    if "sky_origin" in payload:
        from .targeted import sky_query

        cfg = sky_query(ws, payload)
    else:
        cfg = selection({k: v for k, v in payload.items() if k != "background"})
    signature = digest(cfg)
    with lock(path.with_suffix(".lock")):
        now = time.time()
        item = optional(path, {})
        if item.get("status") == "running" and not _expired(item, now):
            if item["signature"] != signature:
                raise Conflict(
                    "An availability check is still running. Finish it or retry shortly."
                )
            item["last_poll"] = now
            save(path, item)
            return _public(item)
        if not slots.acquire(blocking=False):
            raise Conflict("Other archive queries are running. Retry shortly.")
        try:
            key = str(uuid4())
            initial = {
                "request_id": key,
                "signature": signature,
                "status": "running",
                "started": now,
                "updated": now,
                "last_poll": now,
                "message": "Checking public products at MAST.",
            }
            save(path, initial)
            Thread(
                target=_worker,
                args=(path, key, cfg, slots),
                name="roman-metadata",
                daemon=True,
            ).start()
        except Exception:
            slots.release()
            path.unlink(missing_ok=True)
            raise
        return _public(initial)
