from __future__ import annotations

import os
import secrets
import shutil
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException

from .models import JobState, ObservationMetadata, ReductionRequest, ReductionStatus, StartReductionRequest
from .runner import ExoticRunError, inspect_observation, run_reduction
from .store import JobStore
from .executions import JobExecutions, ReductionCancelled, check_cancelled
from .runner import _safe_child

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
executions = JobExecutions(executor)
job_lock = Lock()


def authorize(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = os.environ.get("EXORELAY_WORKER_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Worker authentication is not configured")
    supplied = authorization.removeprefix("Bearer ") if authorization else ""
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Worker authentication failed")


def _run_job(request: ReductionRequest, cancelled: Event) -> None:
    if cancelled.is_set():
        return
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
        check_cancelled(cancelled)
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
        result = run_reduction(request, update, cancelled)
        check_cancelled(cancelled)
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
    except ReductionCancelled:
        store.cancel(request.job_id)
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


def _inspect_job(request: ReductionRequest, cancelled: Event) -> None:
    if cancelled.is_set():
        return
    store.update(
        request.job_id,
        state=JobState.RUNNING,
        progress=3,
        message="Inspecting NASA ZIP",
        error=None,
    )
    try:
        metadata = inspect_observation(request, cancelled=cancelled)
        check_cancelled(cancelled)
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
    except ReductionCancelled:
        store.cancel(request.job_id)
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
    with job_lock:
        try:
            store.create(status)
        except ValueError as exc:
            existing = store.get(request.job_id)
            if existing is not None:
                if request.inspect_only and existing.state == JobState.FAILED:
                    if executions.active(request.job_id):
                        raise HTTPException(status_code=409, detail="This job is still stopping. Try again shortly.")
                    queued = store.update(
                        request.job_id,
                        state=JobState.QUEUED,
                        progress=0,
                        message="Queued for inspection",
                        error=None,
                    )
                    executions.submit(request.job_id, _inspect_job, request)
                    return queued
                return existing
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        executions.submit(request.job_id, _inspect_job if request.inspect_only else _run_job, request)
    return status


@app.post("/jobs/{job_id}/run", response_model=ReductionStatus, status_code=202)
def start_job(job_id: str, request: StartReductionRequest, _: Auth) -> ReductionStatus:
    with job_lock:
        status = store.get(job_id)
        if status is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if status.state != JobState.READY or executions.active(job_id):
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
        executions.submit(job_id, _run_job, reduction)
    return queued


@app.post("/jobs/{job_id}/cancel", response_model=ReductionStatus)
def cancel_job(job_id: UUID, _: Auth) -> ReductionStatus:
    job = str(job_id)
    with job_lock:
        status = store.cancel(job)
        if status is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if status.state != JobState.CANCELLED:
            raise HTTPException(status_code=409, detail="This reduction has already finished.")
    executions.cancel(job)
    return status


@app.delete("/jobs/{job_id}", status_code=204, response_model=None)
def delete_upload(job_id: UUID, _: Auth) -> None:
    job = str(job_id)
    with job_lock:
        status = store.get(job)
        if executions.active(job):
            raise HTTPException(status_code=409, detail="The upload is still stopping. Try removing it again shortly.")
        job_path = _safe_child(Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")).resolve(), job)
        if (status is not None and (status.state not in {JobState.READY, JobState.FAILED, JobState.CANCELLED} or status.progress >= 19)) or (job_path / "exotic.log").exists():
            raise HTTPException(status_code=409, detail="Only an upload that has not started EXOTIC can be removed.")
        if job_path.exists():
            shutil.rmtree(job_path)
        store.delete_upload(job)


@app.get("/jobs/{job_id}", response_model=ReductionStatus)
def get_job(job_id: str, _: Auth) -> ReductionStatus:
    status = store.get(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return status
