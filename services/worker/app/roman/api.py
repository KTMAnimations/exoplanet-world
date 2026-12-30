"""Private worker API. The web gateway derives owner exclusively from the session."""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from threading import BoundedSemaphore
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ..storage import StorageFullError, require_space
from .service import enqueue
from .workspace import Conflict, Workspace

logger = logging.getLogger(__name__)
render_slot = BoundedSemaphore(1)
inventory_slots = BoundedSemaphore(2)


@contextmanager
def errors():
    try:
        yield
    except FileNotFoundError as exc:
        raise HTTPException(404, "Roman run or result unavailable.") from exc
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        from .pipeline import safe_error

        raise HTTPException(400, safe_error(exc, True)) from exc
    except StorageFullError as exc:
        raise HTTPException(507, str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Roman API request failed")
        raise HTTPException(500, "The worker could not process this request.") from exc


@contextmanager
def render():
    if not render_slot.acquire(timeout=15):
        raise HTTPException(429, "Another report is rendering. Retry shortly.")
    try:
        yield
    finally:
        render_slot.release()


def download(data: bytes, name: str):
    png = name.endswith(".png")
    return Response(
        data,
        media_type="image/png" if png else "application/zip",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'{"inline" if png else "attachment"}; filename="{name}"',
        },
    )


def router(root, authorize, require_open):
    api = APIRouter(dependencies=[Depends(authorize)])
    routes = APIRouter(prefix="/roman/{owner}")

    @api.get("/roman-watch")
    def watch_settings():
        from .release_watch import registered

        if os.getenv("EXOPLANET_WORLD_LOCAL_HELPER") == "1":
            raise HTTPException(404, "The local helper does not host Roman runs.")
        with errors():
            return registered(root())

    def workspace(owner: UUID, request: Request):
        if os.getenv("EXOPLANET_WORLD_LOCAL_HELPER") == "1":
            raise HTTPException(404, "The local helper does not host Roman runs.")
        with errors():
            if request.method == "POST":
                require_open()
                if int(request.headers.get("content-length", 0)) > 10 * 1024**2:
                    raise HTTPException(413, "Request too large.")
            return Workspace(root() / ".roman" / str(owner), hosted=True)

    @routes.get("")
    def list_runs(ws: Workspace = Depends(workspace)):
        with errors():
            return {"runs": ws.list_runs()}

    @routes.post("", status_code=202)
    def create(payload: dict, ws: Workspace = Depends(workspace)):
        with errors():
            if "target_origin" in payload:
                from .targeted import create_target

                return create_target(ws, payload)
            return ws.create(payload)

    @routes.post("/inventory")
    def inventory(
        payload: dict, response: Response, ws: Workspace = Depends(workspace)
    ):
        from .inventory import inspect
        from .inventory_jobs import preview
        from .mast_http import ArchiveError

        if payload.get("background") is True or "request_id" in payload:
            with errors():
                result = preview(ws, payload, inventory_slots)
                if result.get("status") == "running":
                    response.status_code = 202
                return result
        if not inventory_slots.acquire(blocking=False):
            raise HTTPException(429, "Another archive query is running. Retry shortly.")
        try:
            with errors():
                try:
                    return inspect(payload)
                except ArchiveError as exc:
                    raise HTTPException(
                        503, "MAST inventory is temporarily unavailable."
                    ) from exc
        finally:
            inventory_slots.release()

    @routes.get("/{run_id}")
    def detail(
        run_id: UUID,
        filter: str = "signals",
        q: str = "",
        offset: int = 0,
        limit: int = 50,
        revision: int | None = None,
        ws: Workspace = Depends(workspace),
    ):
        with errors():
            return ws.detail(
                str(run_id),
                filter=filter,
                q=q,
                offset=offset,
                limit=limit,
                revision=revision,
            )

    @routes.post("/{run_id}")
    def control(run_id: UUID, payload: dict, ws: Workspace = Depends(workspace)):
        if payload.get("action") == "refit":
            from .field_refit import create as create_refit

            with errors(), render():
                return create_refit(ws, str(run_id), payload)
        if set(payload) != {"action"} or not isinstance(payload["action"], str):
            raise HTTPException(400, "Expected one run action.")
        with errors():
            return ws.action(str(run_id), payload["action"])

    @routes.get("/{run_id}/export")
    def export(
        run_id: UUID, revision: int | None = None, ws: Workspace = Depends(workspace)
    ):
        with errors(), render():
            return download(
                ws.export(str(run_id), revision=revision), f"roman-{run_id}.zip"
            )

    @routes.get("/{run_id}/results/{rid}")
    def result(run_id: UUID, rid: str, ws: Workspace = Depends(workspace)):
        with errors():
            return ws.result(str(run_id), rid)

    @routes.post("/{run_id}/results/{rid}")
    def update_result(
        run_id: UUID,
        rid: str,
        payload: dict,
        response: Response,
        ws: Workspace = Depends(workspace),
    ):
        with errors():
            if payload.get("action") == "check_images":
                from .image_check import create_check

                if set(payload) - {"action", "max_exposures", "ramp_policy"}:
                    raise ValueError("Unexpected image-check options.")
                create_check(
                    ws,
                    str(run_id),
                    rid,
                    max_exposures=payload.get("max_exposures", 48),
                    ramp_policy=payload.get("ramp_policy", "recovered"),
                )
                response.status_code = 202
                return ws.result(str(run_id), rid)
            if payload.get("action") in (
                "catalogs",
                "fit",
                "calibrate",
                "historical",
                "ogle",
                "refine",
            ):
                require_space(ws.root, 32 * 1024**2)
                result = enqueue(ws, str(run_id), rid, payload)
                response.status_code = 202
                return result
            if payload.get("action") == "follow_up":
                require_space(ws.root, 32 * 1024**2)
            return ws.update_result(str(run_id), rid, payload)

    @routes.get("/{run_id}/results/{rid}/export")
    def evidence(run_id: UUID, rid: str, ws: Workspace = Depends(workspace)):
        with errors(), render():
            return download(ws.export(str(run_id), rid), f"roman-{rid}.zip")

    @routes.get("/{run_id}/results/{rid}/plot/{kind}")
    def plot(run_id: UUID, rid: str, kind: str, ws: Workspace = Depends(workspace)):
        with errors(), render():
            return download(ws.plot(str(run_id), rid, kind), f"roman-{rid}-{kind}.png")

    api.include_router(routes)
    return api
