"""Internal worker boundary; the public web proxy owns contributor cookies."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictFloat

from .contribution import Contributions
from .limits import CapacityError


class Poll(BaseModel):
    model_config = ConfigDict(extra='forbid')
    instance: UUID
    action: Literal['start', 'heartbeat', 'pause'] = 'heartbeat'
    sequence: int = Field(ge=0, le=2**53-1)
    ready: bool = False
    takeover: bool = False
    protocol: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    job: UUID | None = None
    attempt: UUID | None = None
    progress: int = Field(default=0, ge=0, le=100)


class Submission(BaseModel):
    model_config = ConfigDict(extra='forbid')
    instance: UUID
    attempt: UUID
    trace: list[dict[str, StrictFloat]] = Field(max_length=12)


def router(manager, authorize, ready=lambda: True):
    coordinator = Contributions(manager)
    manager.contributors = coordinator
    def available():
        if not ready() or manager.stopping.is_set():
            raise HTTPException(503, 'Discovery is starting. Retry shortly.')
    api = APIRouter(prefix='/discovery-contribution', dependencies=[Depends(authorize), Depends(available)])

    @api.get('/{peer}')
    def status(peer: UUID):
        with manager.lock:
            coordinator.recover()
            return coordinator.status(peer)

    @api.post('/{peer}/poll')
    def poll(peer: UUID, body: Poll):
        with manager.lock:
            try:
                return coordinator.poll(peer, body)
            except CapacityError as error:
                raise HTTPException(429, str(error)) from None

    @api.get('/{peer}/inputs/{job}')
    def inputs(peer: UUID, job: UUID, instance: UUID, attempt: UUID):
        with manager.lock:
            try:
                path = coordinator.input(peer, instance, job, attempt)
            except (ValueError, FileNotFoundError):
                raise HTTPException(409, 'This assignment expired or was reassigned.') from None
        return FileResponse(path, media_type='application/octet-stream', headers={'Cache-Control':'private, no-store'})

    @api.post('/{peer}/results/{job}')
    def results(peer: UUID, job: UUID, body: Submission):
        with manager.lock:
            try:
                return coordinator.submit(peer, body.instance, job, body.attempt, body.trace)
            except (ValueError, FileNotFoundError):
                raise HTTPException(409, 'This proposal is invalid or its assignment expired.') from None
    return api
