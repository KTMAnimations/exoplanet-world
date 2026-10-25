from __future__ import annotations

import re
import tempfile
from threading import BoundedSemaphore
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse, StreamingResponse

from .adapter import RubinError
from .experiment import export
from .models import ExperimentConfig, StrictModel


class Action(StrictModel):
    action: Literal["pause", "resume", "retry", "cancel", "freeze"]


class EvidenceResponse(StreamingResponse):
    def __init__(self, stream, release, **kwargs):
        self.stream, self.release = stream, release
        super().__init__(iter(lambda: stream.read(1024 * 1024), b""), **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.stream.close()
            self.release()


def router(manager, authorize):
    downloads = BoundedSemaphore(1)
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    api = APIRouter(prefix="/rubin/{owner}", dependencies=[Depends(authorize), Depends(private)])

    def call(operation):
        try:
            return operation()
        except RubinError as exc:
            raise HTTPException(status_code=404 if "not found" in str(exc) else 422, detail=str(exc)) from None

    @api.get("/status")
    def status(owner: UUID):
        return manager.status(str(owner))

    @api.get("/jobs")
    def jobs(owner: UUID):
        # Synthetic software checks are a local developer tool, not website results.
        return {"items": [job for job in call(lambda: manager.jobs(str(owner))) if job.get("mode") != "demo"]}

    @api.post("/jobs")
    def create(owner: UUID, config: ExperimentConfig):
        if config.mode == "demo":
            raise HTTPException(422, detail="Synthetic checks run only with the local developer command. Use Check Rubin access or search Rubin objects.")
        return call(lambda: manager.create(str(owner), config))

    @api.get("/jobs/{job}")
    def get(owner: UUID, job: UUID):
        return call(lambda: manager.get(str(owner), str(job)))

    @api.post("/jobs/{job}")
    def action(owner: UUID, job: UUID, request: Action):
        return call(lambda: manager.action(str(owner), str(job), request.action))

    @api.delete("/jobs/{job}")
    def delete(owner: UUID, job: UUID):
        return call(lambda: manager.delete(str(owner), str(job)))

    @api.get("/jobs/{job}/export")
    def download(owner: UUID, job: UUID):
        call(lambda: manager.get(str(owner), str(job), detail=False))
        if not downloads.acquire(blocking=False):
            raise HTTPException(429, detail="Another evidence download is active; retry in a moment")
        stream = tempfile.TemporaryFile()
        try:
            export(manager.directory(str(owner), str(job)), output=stream)
            return EvidenceResponse(stream, downloads.release, media_type="application/zip",
                headers={"Cache-Control": "private, no-store", "Content-Disposition": f'attachment; filename="rubin-{job}.zip"',
                         "X-Content-Type-Options": "nosniff"})
        except Exception:
            stream.close()
            downloads.release()
            raise

    @api.get("/jobs/{job}/figures/{name}")
    def figure(owner: UUID, job: UUID, name: str):
        call(lambda: manager.get(str(owner), str(job), detail=False))
        if not re.fullmatch(r"figure-[a-f0-9]{20}-band_(median|linear)\.png", name):
            raise HTTPException(status_code=404, detail="Figure not found")
        path = manager.directory(str(owner), str(job)) / name
        if not path.is_file() or path.is_symlink():
            raise HTTPException(status_code=404, detail="Figure not found")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-store",
                                                                  "X-Content-Type-Options": "nosniff"})

    return api
