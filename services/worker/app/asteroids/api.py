from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .archive import ArchiveError


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Search(Strict):
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    ra: float = Field(ge=0, lt=360)
    dec: float = Field(ge=-75, le=75)


class Create(Strict):
    dataset: str | None = Field(default=None, min_length=1, max_length=90, pattern=r"^[A-Za-z0-9_-]+$")
    search: Search | None = None
    survey: Literal[True] | None = None

    @model_validator(mode="after")
    def one_source(self):
        if sum(value is not None for value in (self.dataset, self.search, self.survey)) != 1:
            raise ValueError("Choose an archive survey, image field or archive sequence")
        return self


class Action(Strict):
    action: Literal["cancel", "retry", "continue"]


class FollowupAction(Strict):
    action: Literal['retry', 'cancel']


class Review(Strict):
    decision: Literal["keep", "artifact", "unsure", "unreviewed"]
    observer_code: str = Field(pattern=r"^[A-Z0-9]{1,10}$")
    reviewer_id: UUID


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
        return call(lambda: manager.create(str(owner), request.dataset, search=request.search.model_dump() if request.search else None, survey=bool(request.survey)))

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
        return call(lambda: manager.review(str(owner), str(job), track_id(track), request.decision, observer_code=request.observer_code, reviewer_id=str(request.reviewer_id)))

    @api.post("/jobs/{job}/tracks/{track}/images")
    def images(owner: UUID, job: UUID, track: str):
        return call(lambda: manager.images(str(owner), str(job), track_id(track)))

    @api.post('/jobs/{job}/tracks/{track}/followup')
    def followup(owner: UUID, job: UUID, track: str, request: FollowupAction):
        return call(lambda: manager.followup_action(str(owner), str(job), track_id(track), request.action))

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
        record = call(lambda: manager.export(str(owner), str(job)))
        return JSONResponse(record, headers={"Content-Disposition": f'attachment; filename="asteroids-{job}.json"',
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    return api
