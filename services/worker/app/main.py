from __future__ import annotations

import os
import json
import secrets
import shutil
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field

from .models import JobState, ObservationMetadata, ReductionRequest, ReductionStatus, StartReductionRequest, FrameExclusionsRequest, ReferenceAidRequest, PlateSolveRequest, ComparisonSuggestionRequest, PlanetName
from .runner import ExoticRunError, inspect_observation, run_reduction
from .store import JobStore
from .executions import JobExecutions, ReductionCancelled, check_cancelled
from .runner import _safe_child
from .inspector import calibration_review, refresh_review_settings, frame_preview, validate_calibration_inputs, validate_selection
from .reference_context import reference_context, review_revision
from .preview import frame_pixels, calibrated_selection_preview
from .frame_checks import add_cached_frame_warnings
from .astrometry import plate_solver
from .comparison_stars import comparison_suggester
from .frame_exclusions import load_exclusions, save_exclusions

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
preview_lock = Lock()


def authorize(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = os.environ.get("EXORELAY_WORKER_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Worker authentication is not configured")
    supplied = authorization.removeprefix("Bearer ") if authorization else ""
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Worker authentication failed")


Auth = Annotated[None, Depends(authorize)]


def observation_review(job_id: str) -> dict:
    status = store.get(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    root = _safe_child(Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")).resolve(), job_id)
    path = root / "observation-review.json"
    if not path.exists() and status.state == JobState.READY:
        inspect_observation(ReductionRequest(job_id=job_id, archive_path=f"{job_id}/input.zip"))
    if not path.exists():
        raise HTTPException(status_code=409, detail="The observation is not ready for review.")
    return refresh_review_settings(root / "dataset", json.loads(path.read_text(encoding="utf-8")))


def standard_filters() -> list[str]:
    from exotic.api.filters import fwhm
    return sorted(fwhm)


@app.get("/jobs/{job_id}/review")
def get_review(job_id: UUID, _: Auth) -> dict:
    review = observation_review(str(job_id))
    revision = review_revision(review)
    root = _safe_child(Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")).resolve(), str(job_id))
    with preview_lock:
        review = add_cached_frame_warnings(root / "dataset", review, revision)
    review["excluded_frames"] = load_exclusions(root, review, revision)
    retained = [frame for frame in review["frames"] if frame["path"] not in review["excluded_frames"] and not frame["error"]]
    review["calibration_review"] = calibration_review(root / "dataset", retained)
    review["calibrations"] = {kind: count > 0 for kind, count in review["calibration_review"]["counts"].items()}
    review["revision"] = revision
    review["filters"] = standard_filters()
    return review


@app.patch("/jobs/{job_id}/review")
def update_exclusions(job_id: UUID, request: FrameExclusionsRequest, _: Auth) -> dict:
    job = str(job_id)
    with job_lock:
        status = store.get(job)
        if status is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if status.state != JobState.READY or executions.active(job):
            raise HTTPException(status_code=409, detail="The observation is not ready for editing.")
        review = observation_review(job)
        if request.revision != review_revision(review):
            raise HTTPException(status_code=409, detail="The observation changed. Reload its review.")
        root = _safe_child(Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")).resolve(), job)
        try:
            paths = save_exclusions(root, review, request.revision, request.excluded_frames)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        review["calibration_review"] = calibration_review(root / "dataset", [frame for frame in review["frames"] if frame["path"] not in paths and not frame["error"]])
        return {"excluded_frames": paths, "calibration_review": review["calibration_review"],
                "calibrations": {kind: count > 0 for kind, count in review["calibration_review"]["counts"].items()}}


@app.get("/jobs/{job_id}/frames/{index}")
def get_frame(job_id: UUID, index: int, _: Auth, format: str = "png"):
    job = str(job_id)
    review = observation_review(job)
    if index < 0 or index >= len(review["frames"]):
        raise HTTPException(status_code=404, detail="Frame not found")
    frame = review["frames"][index]
    if frame["error"]:
        raise HTTPException(status_code=422, detail="This frame cannot be previewed.")
    root = _safe_child(Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")).resolve(), job)
    if format == "pixels":
        try:
            return JSONResponse(frame_pixels(root / "dataset", reference_context(root / "dataset", frame["path"])),
                                headers={"Cache-Control": "private, no-store"})
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if format != "png":
        raise HTTPException(status_code=422, detail="Unknown preview format")
    destination = root / "previews" / f"{index}.png"
    with preview_lock:
        if not destination.exists():
            try:
                frame_preview(root / "dataset", frame, destination)
            except (OSError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
    return FileResponse(destination, media_type="image/png", headers={"Cache-Control": "private, no-store"})


def aid_context(job_id: UUID, reference_file: str, revision: str) -> tuple[Path, dict]:
    job = str(job_id)
    status = store.get(job)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if status.state != JobState.READY or executions.active(job):
        raise HTTPException(status_code=409, detail="Image aids are available before starting EXOTIC.")
    observation_review(job)
    dataset = _safe_child(Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")).resolve(), job) / "dataset"
    try:
        return dataset, reference_context(dataset, reference_file, revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/jobs/{job_id}/selection/calibrate")
def calibrate_preview(job_id: UUID, request: ReferenceAidRequest, _: Auth) -> dict:
    dataset, context = aid_context(job_id, request.reference_file, request.revision)
    try:
        with preview_lock:
            return calibrated_selection_preview(dataset, context)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/jobs/{job_id}/selection/solve")
def solve_status(job_id: UUID, _: Auth, reference_file: str, revision: str, planet_name: PlanetName) -> dict:
    dataset, context = aid_context(job_id, reference_file, revision)
    return plate_solver.status(dataset, context, planet_name=planet_name)


@app.post("/jobs/{job_id}/selection/solve", status_code=202)
def solve_reference(job_id: UUID, request: PlateSolveRequest, _: Auth) -> dict:
    dataset, context = aid_context(job_id, request.reference_file, request.revision)
    try:
        with preview_lock:
            return plate_solver.start(dataset, calibrated=request.calibrated, planet_name=request.planet_name,
                                      api_key=request.api_key, reference=context, solver=request.solver)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/jobs/{job_id}/selection/suggestions", status_code=202)
def suggest_comparisons(job_id: UUID, request: ComparisonSuggestionRequest, _: Auth) -> dict:
    dataset, context = aid_context(job_id, request.reference_file, request.revision)
    try:
        with preview_lock:
            return comparison_suggester.start(dataset, context, request)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/jobs/{job_id}/selection/suggestions")
def comparison_status(job_id: UUID, _: Auth, reference_file: str, revision: str, planet_name: PlanetName,
                      target_x: Annotated[int, Field(ge=0)], target_y: Annotated[int, Field(ge=0)],
                      filter_name: Annotated[str, Field(min_length=1, max_length=80)], calibrated: bool = False,
                      method: Literal["aavso", "gaia", "hybrid"] = "hybrid") -> dict:
    dataset, context = aid_context(job_id, reference_file, revision)
    request = ComparisonSuggestionRequest(reference_file=reference_file, revision=revision, planet_name=planet_name,
        target=(target_x, target_y), filter_name=filter_name, calibrated=calibrated, method=method)
    try:
        return comparison_suggester.status(dataset, context, request)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.delete("/jobs/{job_id}/selection/solve")
def stop_solve(job_id: UUID, _: Auth, reference_file: str, revision: str, planet_name: PlanetName) -> dict:
    dataset, context = aid_context(job_id, reference_file, revision)
    return plate_solver.cancel(dataset, context, planet_name=planet_name)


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
        try:
            review = observation_review(job_id)
            retained = validate_selection(request.selection, review["frames"])
            dataset = _safe_child(Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")).resolve(), job_id) / "dataset"
            validate_calibration_inputs(dataset, retained)
            if request.selection.filter_name not in standard_filters() and request.selection.filter_min_nm is None:
                raise ValueError("Select an EXOTIC standard filter, or supply measured wavelength bounds for a custom filter.")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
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
            selection=request.selection,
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
    root = _safe_child(Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")).resolve(), job)
    if (root / "observation-review.json").exists():
        plate_solver.cancel_all(root / "dataset")
        comparison_suggester.cancel_all(root / "dataset")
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
            with preview_lock:
                plate_solver.cancel_all(job_path / "dataset")
                comparison_suggester.cancel_all(job_path / "dataset")
                shutil.rmtree(job_path)
        store.delete_upload(job)


@app.get("/jobs/{job_id}", response_model=ReductionStatus)
def get_job(job_id: str, _: Auth) -> ReductionStatus:
    status = store.get(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return status
