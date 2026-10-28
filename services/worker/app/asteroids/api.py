from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .archive import ArchiveError


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Create(Strict):
    dataset: str = Field(min_length=1, max_length=90, pattern=r"^[A-Za-z0-9_-]+$")


class Action(Strict):
    action: Literal["cancel", "retry"]


class Review(Strict):
    decision: Literal["keep", "artifact", "unsure", "unreviewed"]


def router(manager, authorize):
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"
    api = APIRouter(prefix="/asteroids/{owner}", dependencies=[Depends(authorize), Depends(private)])

    def call(fn):
        try:
            return fn()
        except ArchiveError as exc:
            raise HTTPException(404 if "not found" in str(exc) else 422, detail=str(exc)) from None

    def track_id(track):
        if not re.fullmatch(r"[a-f0-9]{20}", track):
            raise HTTPException(404, detail="Candidate not found")
        return track

    @api.get("/catalog")
    def catalog(owner: UUID):
        return {**manager.catalog(), "benchmark": manager.benchmark()}

    @api.get("/jobs")
    def jobs(owner: UUID):
        return {"items": manager.jobs(str(owner))}

    @api.post("/jobs")
    def create(owner: UUID, request: Create):
        return call(lambda: manager.create(str(owner), request.dataset))

    @api.get("/jobs/{job}")
    def get(owner: UUID, job: UUID):
        return call(lambda: manager.get(str(owner), str(job)))

    @api.post("/jobs/{job}")
    def action(owner: UUID, job: UUID, request: Action):
        return call(lambda: manager.action(str(owner), str(job), request.action))

    @api.delete("/jobs/{job}")
    def delete(owner: UUID, job: UUID):
        return call(lambda: manager.delete(str(owner), str(job)))

    @api.post("/jobs/{job}/tracks/{track}/review")
    def review(owner: UUID, job: UUID, track: str, request: Review):
        return call(lambda: manager.review(str(owner), str(job), track_id(track), request.decision))

    @api.post("/jobs/{job}/tracks/{track}/images")
    def images(owner: UUID, job: UUID, track: str):
        return call(lambda: manager.images(str(owner), str(job), track_id(track)))

    @api.get("/jobs/{job}/tracks/{track}/frames/{frame}")
    def frame(owner: UUID, job: UUID, track: str, frame: int):
        record = call(lambda: manager.get(str(owner), str(job)))
        track_id(track)
        candidate = next((t for t in (record.get("result") or {}).get("tracks", []) if t["id"] == track), None)
        if not candidate or candidate["images"].get("state") != "ready" or not 0 <= frame < len(candidate["images"]["frames"]):
            raise HTTPException(404, detail="Frame not found")
        path = manager.directory(str(owner), str(job)) / track / f"frame-{frame}.png"
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404, detail="Frame not found")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @api.get("/jobs/{job}/export")
    def export(owner: UUID, job: UUID):
        record = call(lambda: manager.get(str(owner), str(job)))
        return JSONResponse(record, headers={"Content-Disposition": f'attachment; filename="asteroids-{job}.json"',
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    return api
