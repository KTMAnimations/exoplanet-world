from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from fastapi import FastAPI, HTTPException

from .models import JobState, ReductionRequest, ReductionStatus
from .runner import ExoticRunError, run_reduction

app = FastAPI(
    title="TransitBridge EXOTIC Worker",
    version="0.1.0",
    docs_url="/docs",
)

_jobs: dict[str, ReductionStatus] = {}
_lock = Lock()
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="exotic")


def _set_status(job_id: str, **updates: object) -> None:
    with _lock:
        current = _jobs[job_id]
        _jobs[job_id] = current.model_copy(update=updates)


def _run_job(request: ReductionRequest) -> None:
    _set_status(
        request.job_id,
        state=JobState.RUNNING,
        progress=3,
        message="Preparing reduction workspace",
    )

    def update(progress: int, message: str) -> None:
        _set_status(request.job_id, progress=progress, message=message)

    try:
        artifacts = run_reduction(
            job_id=request.job_id,
            dataset_directory=request.dataset_directory,
            initialization=request.initialization,
            demo=request.demo,
            progress=update,
        )
        _set_status(
            request.job_id,
            state=JobState.SUCCEEDED,
            progress=100,
            message="Reduction complete",
            artifacts=artifacts,
        )
    except (ExoticRunError, OSError, ValueError) as exc:
        _set_status(
            request.job_id,
            state=JobState.FAILED,
            message="Reduction failed",
            error=str(exc),
        )


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "transitbridge-worker", "status": "ok"}


@app.post("/jobs", response_model=ReductionStatus, status_code=202)
def create_job(request: ReductionRequest) -> ReductionStatus:
    with _lock:
        if request.job_id in _jobs:
            raise HTTPException(status_code=409, detail="Job already exists")
        status = ReductionStatus(
            job_id=request.job_id,
            state=JobState.QUEUED,
            progress=0,
            message="Queued",
        )
        _jobs[request.job_id] = status
    _executor.submit(_run_job, request)
    return status


@app.get("/jobs/{job_id}", response_model=ReductionStatus)
def get_job(job_id: str) -> ReductionStatus:
    with _lock:
        status = _jobs.get(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return status
