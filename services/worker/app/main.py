from __future__ import annotations

import os
import secrets
import zipfile
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException

from .models import JobState, ObservationMetadata, ReductionRequest, ReductionStatus, StartReductionRequest
from .runner import ExoticRunError, inspect_observation, run_reduction
from .store import JobStore

app = FastAPI(
    title="Exoplanet World EXOTIC Worker",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
)

store = JobStore()
executor = ThreadPoolExecutor(
    max_workers=int(os.environ.get("EXORELAY_WORKER_CONCURRENCY", "1")),
    thread_name_prefix="exotic",
)


def authorize(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = os.environ.get("EXORELAY_WORKER_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Worker authentication is not configured")
    supplied = authorization.removeprefix("Bearer ") if authorization else ""
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Worker authentication failed")


def _run_job(request: ReductionRequest) -> None:
    store.update(
        request.job_id,
        state=JobState.RUNNING,
        progress=3,
        message="Preparing observation",
        error=None,
    )

    def update(
        progress: int,
        message: str,
        metadata: ObservationMetadata | None = None,
    ) -> None:
        details: dict[str, object] = {"progress": progress, "message": message}
        if metadata is not None:
            details.update(
                target=metadata.target,
                telescope=metadata.telescope,
                observed_at=metadata.observed_at,
                frame_count=metadata.frame_count,
            )
        store.update(request.job_id, **details)

    try:
        result = run_reduction(request, update)
        store.update(
            request.job_id,
            state=JobState.SUCCEEDED,
            progress=100,
            message="Reduction complete",
            target=result.metadata.target,
            telescope=result.metadata.telescope,
            observed_at=result.metadata.observed_at,
            frame_count=result.metadata.frame_count,
            artifacts=result.artifacts,
            quality=result.quality,
            error=None,
        )
    except (ExoticRunError, OSError, ValueError, zipfile.BadZipFile) as exc:
        store.update(
            request.job_id,
            state=JobState.FAILED,
            message="Reduction failed",
            error=str(exc),
        )
    except Exception as exc:
        store.update(
            request.job_id,
            state=JobState.FAILED,
            message="Reduction failed",
            error=f"Unexpected worker error: {exc}",
        )


def _inspect_job(request: ReductionRequest) -> None:
    store.update(
        request.job_id,
        state=JobState.RUNNING,
        progress=3,
        message="Inspecting NASA ZIP",
        error=None,
    )
    try:
        metadata = inspect_observation(request)
        store.update(
            request.job_id,
            state=JobState.READY,
            progress=18,
            message="Data identified",
            target=metadata.target,
            telescope=metadata.telescope,
            observed_at=metadata.observed_at,
            frame_count=metadata.frame_count,
            artifacts=[],
            error=None,
        )
    except (ExoticRunError, OSError, ValueError, zipfile.BadZipFile) as exc:
        store.update(
            request.job_id,
            state=JobState.FAILED,
            message="Inspection failed",
            error=str(exc),
        )
    except Exception as exc:
        store.update(
            request.job_id,
            state=JobState.FAILED,
            message="Inspection failed",
            error=f"Unexpected worker error: {exc}",
        )


Auth = Annotated[None, Depends(authorize)]


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "exoplanet-world-worker", "status": "ok"}


@app.post("/jobs", response_model=ReductionStatus, status_code=202)
def create_job(request: ReductionRequest, _: Auth) -> ReductionStatus:
    status = ReductionStatus(
        job_id=request.job_id,
        state=JobState.QUEUED,
        progress=0,
        message="Queued",
    )
    try:
        store.create(status)
    except ValueError as exc:
        existing = store.get(request.job_id)
        if existing is not None:
            if request.inspect_only and existing.state == JobState.FAILED:
                queued = store.update(
                    request.job_id,
                    state=JobState.QUEUED,
                    progress=0,
                    message="Queued for inspection",
                    error=None,
                )
                executor.submit(_inspect_job, request)
                return queued
            return existing
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    executor.submit(_inspect_job if request.inspect_only else _run_job, request)
    return status


@app.post("/jobs/{job_id}/run", response_model=ReductionStatus, status_code=202)
def start_job(job_id: str, request: StartReductionRequest, _: Auth) -> ReductionStatus:
    status = store.get(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if status.state != JobState.READY:
        raise HTTPException(status_code=409, detail="Job is not ready to run")
    queued = store.update(
        job_id,
        state=JobState.QUEUED,
        progress=19,
        message="Queued for EXOTIC",
        error=None,
    )
    reduction = ReductionRequest(
        job_id=job_id,
        archive_path=f"{job_id}/input.zip",
        observer_code=request.observer_code,
    )
    executor.submit(_run_job, reduction)
    return queued


@app.get("/jobs/{job_id}", response_model=ReductionStatus)
def get_job(job_id: str, _: Auth) -> ReductionStatus:
    status = store.get(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return status
