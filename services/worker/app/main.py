from __future__ import annotations

import os
import asyncio
import logging
from contextlib import asynccontextmanager, contextmanager, suppress, ExitStack
import json
import re
import secrets
import sqlite3
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, FileResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from pydantic import Field

from .models import JobState, ObservationMetadata, ReductionRequest, ReductionStatus, StartReductionRequest, StartRefitRequest, FilterRefitRequest, FrameExclusionsRequest, ReferenceAidRequest, PlateSolveRequest, ComparisonSuggestionRequest, ComparisonDiagnosticsRequest, CatalogRetryRequest, TargetCheckRequest, PlanetName, LocalResultRequest
from .runner import ExoticRunError, inspect_observation, run_reduction, archive_reduction_log
from .storage import cleanup_generated, remove_science_input, require_space, StorageFullError, touch_cache, mark_submitted
from .store import JobStore
from .executions import JobExecutions, ReductionCancelled, check_cancelled
from .runner import _safe_child
from . import removal
from .exotic_fit_validation import MINIMUM_FIT_FRAMES, validate_frame_count
from .inspector import calibration_review, refresh_review_settings, validate_calibration_inputs, validate_selection
from .reference_context import reference_context, review_revision
from .preview import frame_pixels, calibrated_selection_preview
from .frame_checks import add_cached_frame_warnings
from .frame_preparation import frame_preparation
from .astrometry import plate_solver
from . import browser_plate_solve
from . import input_retention
from . import drain
from .comparison_stars import comparison_suggester
from .comparison_diagnostics import diagnostics
from .frame_exclusions import load_exclusions, save_exclusions
from .report_refit import inspect_report, parse_report
from .color_camera import color_review
from .microobservatory import MANIFEST, archive as microobservatory, import_archive
from .lco import MANIFEST as LCO_MANIFEST, archive as lco, import_archive as import_lco
from .lco_resources import initial_import_bytes, pending_import_bytes, reserve_queued_import
from .transit_model import nasa_parameters, saved_result, report_result, curve_from_text
from .lco_recent import recent_targets
from .liverpool import MANIFEST as LIVERPOOL_MANIFEST, archive as liverpool, import_archive as import_liverpool
from .liverpool_recent import recent_targets as liverpool_recent
from . import raw_archives
from .aavso_records import record_count as aavso_record_count
from .models import PublishedTransitRequest

@asynccontextmanager
async def lifespan(_app):
    async def maintain():
        from .noirlab_transfers import transfers
        while True:
            try:
                await asyncio.to_thread(transfers.cleanup)
                expired = await asyncio.to_thread(cleanup_inactive_inputs)
                result = await asyncio.to_thread(cleanup_storage)
                if expired.get("expired_bytes"):
                    logging.getLogger("uvicorn.error").info("Expired inactive inputs: %s", expired)
                if result.get("science_input_bytes") or result.get("preview_bytes") or result.get("submitted_input_bytes") or result.get("result_bytes_saved"):
                    logging.getLogger("uvicorn.error").info("Generated-file cleanup: %s", result)
            except Exception:
                logging.getLogger(__name__).exception("Storage maintenance failed")
            await asyncio.sleep(300)
    catalog_stopping = Event()
    roman_threads = []
    if os.environ.get('EXOPLANET_WORLD_LOCAL_HELPER') != '1':
        from . import nasa_snapshot
        from .roman.service import serve as roman_serve
        for priority in (False, True):
            thread = Thread(target=roman_serve, args=(store.path.parent, catalog_stopping, executions.count),
                            kwargs={"priority": priority},
                            name="roman-follow-up" if priority else "roman-survey", daemon=True)
            thread.start()
            roman_threads.append(thread)
        #fallback copy only while nasa offline
        Thread(target=nasa_snapshot.maintain, args=(nasa_snapshot.folder(store.path.parent), catalog_stopping),
               name="nasa-catalog-copy", daemon=True).start()
    #folders deleted before last restart
    removal.sweep(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve())
    task = asyncio.create_task(maintain())
    try:
        yield
    finally:
        catalog_stopping.set()
        for thread in roman_threads:
            await asyncio.to_thread(thread.join, 8)
        liverpool_recent.close()
        recent_targets.close()  #write pending lco index
        raw_archives.close()
        aavso_record_count.close()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(
    lifespan=lifespan,
    title="Exoplanet World EXOTIC Worker",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
)


@app.exception_handler(sqlite3.OperationalError)
async def busy_database(request: Request, exc: sqlite3.OperationalError):
    #locked database is safe to retry
    if "locked" not in str(exc):
        raise exc
    logging.warning("Database busy for %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "Busy. Retry shortly."}, status_code=503, headers={"Retry-After": "5"})

store = JobStore()
executor = ThreadPoolExecutor(
    max_workers=int(os.environ.get("EXOPLANET_WORLD_WORKER_CONCURRENCY", "1")),
    thread_name_prefix="exotic",
)
executions = JobExecutions(executor)
#imports must not wait for reductions
import_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="archive-import")
#slow sequences cannot occupy general imports
noirlab_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="noirlab-import")
job_lock = Lock()
preview_lock = Lock()
#one download per account at a time
ACCOUNT_DOWNLOADS = 1
ACCOUNT = re.compile(r"[a-fA-F0-9-]{0,64}")


def require_download_turn(account: str) -> None:
    if account and sum(executions.count(executor=pool, owner=account)
                       for pool in (import_executor, noirlab_executor)) >= ACCOUNT_DOWNLOADS:
        raise HTTPException(status_code=409, detail="Waiting for your other download to finish.")


def submit_job(job_id, operation, request, *, executor=None, previous=None, owner="", manifest=None, measured=None):
    """rejected submission must not stay queued"""
    release = None
    try:
        #include retries and input restores
        if executor is import_executor and (store.path.parent / job_id / raw_archives.MANIFESTS["noirlab"]).is_file():
            executor = noirlab_executor
        if measured is not None:
            release = reserve_queued_import(store.path.parent.resolve() / job_id, len(manifest["files"]), measured)
        future = executions.submit(job_id, operation, request, executor=executor, owner=owner)
    except Exception as exc:
        if release:
            release()
        if previous is None:
            store.update(job_id, state=JobState.FAILED, message="Could not queue this observation",
                         error="The worker could not accept this observation. Retry in a moment.")
        else:
            store.update(job_id, state=previous.state, progress=previous.progress,
                         message=previous.message, error=previous.error)
        logging.getLogger(__name__).exception("Could not enqueue observation %s", job_id)
        raise HTTPException(status_code=503, detail="The worker could not accept this observation. Retry in a moment.") from exc
    if release:
        future.add_done_callback(release)
    if executor is noirlab_executor and manifest and manifest.get("provider") == "noirlab":
        from .noirlab_transfers import transfers
        transfers.watch(job_id, manifest, future)


@contextmanager
def storage_turn(*, idle_only: bool = False):
    """take worker locks per observation"""
    with ExitStack() as held:
        for lock in (job_lock, preview_lock, executions.lock, frame_preparation.lock,
                     plate_solver.lock, comparison_suggester.lock, diagnostics.lock):
            if not lock.acquire(blocking=False):
                yield False
                return
            held.callback(lock.release)
        yield not (idle_only and (executions.jobs or any(
            manager.tasks for manager in (frame_preparation, plate_solver, comparison_suggester, diagnostics))))


class _LiveStates:
    """read state when turn comes"""
    def get(self, job: str, default=None):
        return job_states([job]).get(job, default)


def cleanup_storage() -> dict:
    #pass stops while anything is busy
    with storage_turn(idle_only=True) as free:
        if not free:
            return {"skipped": "busy"}
    return cleanup_generated(store.path.parent, _LiveStates(), turn=lambda: storage_turn(idle_only=True),
        budget=int(os.environ.get("EXOPLANET_WORLD_PREVIEW_CACHE_BYTES", 2 * 1024**3)))


EXPIRABLE = {"ready", "failed", "cancelled", "succeeded"}


def input_tasks_active(root):
    paths = [path for manager in (frame_preparation, plate_solver, comparison_suggester, diagnostics)
             for path in [*manager.tasks, *getattr(manager, "catalog_tasks", {})]]
    return any(path.parent in (root, root.parent / f"browser-solve-{root.name}") for path in paths)


def cleanup_inactive_inputs(job_id: str | None = None) -> dict:
    removed, count, busy = 0, 0, 0
    for job, listed in job_states(None if job_id is None else [job_id]).items():
        root = store.path.parent / job
        #cheap unlocked look before taking locks
        if listed not in EXPIRABLE or root.is_symlink() or not root.is_dir():
            continue
        try:
            saved = input_retention.record(root)
            if time.time() - input_retention.last_used(root, saved) < input_retention.idle_seconds(listed, root):
                continue
            if saved.get("expired_at") and next(input_retention.sources(root), None) is None:
                continue
        except (OSError, ValueError, KeyError, TypeError):
            pass  #rechecked under locks where failures log
        with storage_turn() as free:
            if not free:
                busy += 1
                continue
            state = job_states([job]).get(job)
            if state not in EXPIRABLE or executions.active(job):
                continue
            if input_tasks_active(root):
                continue
            if root.is_dir() and not root.is_symlink():
                try:
                    size = input_retention.expire(root, idle=input_retention.idle_seconds(state, root))
                    removed += size
                    count += bool(size)
                except (OSError, ValueError, KeyError, TypeError):
                    logging.getLogger(__name__).exception("Could not expire inputs for %s", job)
    return {"expired_bytes": removed, "expired_jobs": count, **({"busy_jobs": busy} if busy else {})}


def job_states(job_ids: list[str] | None = None) -> dict[str, str]:
    with store._connect() as connection:
        if job_ids is None:
            return {row["job_id"]: row["state"] for row in connection.execute("SELECT job_id, state FROM jobs")}
        marks = ",".join("?" * len(job_ids))
        return {row["job_id"]: row["state"] for row in connection.execute(f"SELECT job_id, state FROM jobs WHERE job_id IN ({marks})", job_ids)} if job_ids else {}


def require_capacity(additional: int = 0) -> None:
    try:
        require_space(store.path.parent, additional)
    except StorageFullError:
        cleanup_storage()
        try:
            require_space(store.path.parent, additional)
        except StorageFullError as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc


def require_open() -> None:
    """refuse work a restart would cut"""
    if drain.draining(store.path.parent):
        raise HTTPException(status_code=409, detail=drain.MESSAGE)


def authorize(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = os.environ.get("EXOPLANET_WORLD_WORKER_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Worker authentication is not configured")
    supplied = authorization.removeprefix("Bearer ") if authorization else ""
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Worker authentication failed")


Auth = Annotated[None, Depends(authorize)]


if os.environ.get("EXOPLANET_WORLD_LOCAL_HELPER") != "1":
    from .roman.api import router as roman_router

    app.include_router(roman_router(lambda: store.path.parent, authorize, require_open))


@app.get("/storage/expired-inputs")
def expired_input_uploads(_: Auth):
    result = []
    data = Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", "/data"))
    states = job_states()
    for root in store.path.parent.iterdir():
        if input_retention.JOB_ID.fullmatch(root.name) and root.is_dir() and not root.is_symlink():
            saved = input_retention.record(root)
            if (saved.get("expired_at") and time.time() - input_retention.last_used(root, saved) >= input_retention.idle_seconds(states.get(root.name), root)
                    and any((data / root.name / name).is_file() for name in ("input.zip", "input.txt"))):
                result.append({"job_id": root.name, "expired_at": saved["expired_at"]})
    return {"items": result}


@app.get("/jobs/{job_id}/inputs")
def observation_input_status(job_id: UUID, _: Auth):
    cleanup_inactive_inputs(str(job_id))
    root = store.path.parent / str(job_id)
    return input_retention.status(root, input_retention.idle_seconds(job_states([str(job_id)]).get(str(job_id)), root))


@app.post("/storage/input-status")
def observation_input_statuses(job_ids: Annotated[list[UUID], Body(max_length=100)], _: Auth):
    #read only so lists never extend retention
    states = job_states([str(job) for job in job_ids])
    return {"items": {str(job): input_retention.status(store.path.parent / str(job), input_retention.idle_seconds(states.get(str(job)), store.path.parent / str(job))) for job in job_ids}}


@app.post("/storage/input-usage")
def observation_input_usage(job_ids: Annotated[list[UUID], Body(max_length=500)], _: Auth):
    """source bytes held now read only"""
    total = 0
    for job in {str(job) for job in job_ids}:
        try:
            total += input_retention.held_bytes(store.path.parent / job)
        except OSError:
            pass  #files may change while counting
    return {"bytes": total}


@app.post("/jobs/{job_id}/inputs/offload")
def offload_archive_inputs(job_id: UUID, payload: dict, _: Auth):
    from .execution_workspace import export_workspace, import_workspace
    job = str(job_id)
    root = store.path.parent / job
    reclaim = payload.get("reclaim") is True
    with storage_turn() as free:
        if not free or executions.active(job) or input_tasks_active(root):
            raise HTTPException(status_code=409, detail="Observation is busy.")
        state = job_states([job]).get(job)
        if state != "ready" and not (reclaim and state == "failed"):
            raise HTTPException(status_code=409, detail="Observation is busy.")
        try:
            input_retention.verify_archive(root)
            status = input_retention.status(root)
            if status["expired"] and payload.get("workspace") is None:
                return status
            idle = (60 if state == "failed" else 300) if reclaim else 0
            if reclaim and (payload.get("workspace") is not None or time.time() - status["last_used_at"] < idle):
                raise HTTPException(status_code=409, detail="Observation is busy.")
            if payload.get("workspace") is not None:
                import_workspace(root, payload["workspace"])
            #failed imports may lack a review
            if state == "ready" or (root / "observation-review.json").exists():
                input_retention.write(root / "input-restore-workspace.json", export_workspace(root))
            input_retention.expire(root, idle=idle)
            return input_retention.status(root)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise HTTPException(status_code=409, detail="Could not verify the archive and saved review.") from error


@app.post("/jobs/{job_id}/inputs/touch")
def observation_input_touch(job_id: UUID, _: Auth):
    cleanup_inactive_inputs(str(job_id))
    with job_lock:
        root = store.path.parent / str(job_id)
        return input_retention.touch(root, idle=input_retention.idle_seconds(job_states([str(job_id)]).get(str(job_id)), root))


def queue_input_restore(job: str, observer_code: str | None, workspace=None, account: str = ""):
    if workspace is not None:
        from .execution_workspace import write_json, MAX_STATE_BYTES
        try:
            valid = (isinstance(workspace, dict) and workspace.get('version') == 1
                     and len(json.dumps(workspace, allow_nan=False)) <= MAX_STATE_BYTES)
        except (TypeError, ValueError):
            valid = False
        if not valid:
            raise HTTPException(status_code=422, detail='Invalid transferred workspace.')
    root = store.path.parent / job
    with job_lock, preview_lock:
        current = store.get(job)
        if workspace_busy(job) or current and current.state in (JobState.RUNNING, JobState.QUEUED):
            raise HTTPException(status_code=409, detail="Wait for the active operation to finish before restoring inputs.")
        if not input_retention.status(root)["expired"]:
            if current:
                return current
            raise HTTPException(status_code=404, detail="Observation inputs are unavailable.")
        archive = any((root / name).is_file() for name in input_retention.MANIFESTS)
        if archive:
            require_download_turn(account)
        data = Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", "/data")) / job
        source = next((name for name in ("input.zip", "input.txt") if (data / name).is_file()), None)
        if not archive and not source:
            raise HTTPException(status_code=410, detail="Upload the original ZIP or report to restore this observation.")
        input_retention.expire(root)  #remove pixels from interrupted restore
        saved = input_retention.record(root)
        saved["last_used_at"] = time.time()
        input_retention.write(root / input_retention.MARKER, saved)
        if workspace is not None:
            write_json(root / 'execution-handoff.json', workspace)
        if current:
            input_retention.write(root / "input-restore-state.json", current.model_dump(mode="json"))
            queued = store.queue_input_restore(job)
        else:
            queued = ReductionStatus(job_id=job, state=JobState.QUEUED, progress=0, message="Restoring observation inputs")
            store.create(queued)
        request = ReductionRequest(job_id=job, archive_path=f"{job}/{source or 'input.zip'}", observer_code=observer_code,
                                   account=account, inspect_only=True)
        submit_job(job, _inspect_job, request, executor=import_executor, previous=current, owner=account)
        return queued


@app.post("/jobs/{job_id}/inputs/restore", response_model=ReductionStatus, status_code=202)
def restore_observation_inputs(job_id: UUID, _: Auth, observer_code: Annotated[str | None, Body(embed=True)] = None,
                               account: Annotated[str, Body(embed=True, pattern=r"^[a-fA-F0-9-]{0,64}$")] = ""):
    require_open()
    require_capacity(128 * 1024**2)
    return queue_input_restore(str(job_id), observer_code, account=account)


class _BrowserFrameResponse(FileResponse):
    #reduce thread switches for large frames
    chunk_size = 512 * 1024


@app.get("/jobs/{job_id}/browser-prefetch")
async def prefetch_browser_source(job_id: UUID, request: Request, _auth: Auth, frame: int | None = None,
                                  selection: str | None = None, token: str | None = None):
    #keep storage waits off the event loop
    return await asyncio.to_thread(_prefetch_browser_source, job_id, request, frame, selection, token)


def _prefetch_browser_source(job_id, request, frame, selection, token):
    from .browser_import import SelectionPending, status, original, zip_chunks
    job = store.get(str(job_id))
    if job is None:
        raise HTTPException(status_code=404, detail="Observation not found")
    if job.progress >= 19 or job.state not in {JobState.QUEUED, JobState.RUNNING, JobState.READY, JobState.FAILED, JobState.CANCELLED}:
        raise HTTPException(status_code=409, detail="Only archive imports can be copied while downloading.")
    root = _safe_child(store.path.parent, str(job_id))
    if input_retention.status(root)["expired"]:
        raise HTTPException(status_code=410, detail="Restore this observation's inputs first.")
    if frame is not None or token is not None:
        input_retention.touch(root)
    try:
        if token is not None:
            current = status(root, job.state.value)
            if current["provider"] != "microobservatory" or current.get("zip", {}).get("token") != token or frame is not None:
                raise ValueError("This archive download was restarted.")
            def state():
                current = store.get(str(job_id))
                return current.state.value if current else "deleting"
            return StreamingResponse(zip_chunks(root, token, request, state),
                                     media_type="application/zip", headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"})
        if frame is not None:
            path, record = original(root, frame, selection)
            return _BrowserFrameResponse(path, media_type="application/fits", stat_result=path.stat(), headers={
                "X-Browser-Source-Sha256": record["sha256"], "Cache-Control": "private, no-store"})
        return JSONResponse(status(root, job.state.value), headers={"Cache-Control": "private, no-store"})
    except SelectionPending as error:
        if token is None and frame is None and job.state in {JobState.QUEUED, JobState.RUNNING}:
            return JSONResponse({"pending": True}, status_code=202, headers={"Cache-Control": "private, no-store"})
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (ValueError, OSError, KeyError, TypeError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/jobs/{job_id}/import-preview")
async def import_frame_preview(job_id: UUID, _auth: Auth, frame: int):
    """512 pixel preview of one original frame"""
    return await asyncio.to_thread(_import_frame_preview, job_id, frame)


def _import_frame_preview(job_id, frame):
    job = store.get(str(job_id))
    if job is None:
        raise HTTPException(status_code=404, detail="Observation not found")
    root = _safe_child(store.path.parent, str(job_id))
    if input_retention.status(root)["expired"]:
        raise HTTPException(status_code=410, detail="These inputs are no longer stored.")
    from .archive_providers import PROVIDERS, provider_for_root
    from .browser_lco_inputs import frame_index, _frame
    from .preview import _image_preview

    try:
        provider = provider_for_root(root)
        if not provider or not (root / "dataset" / PROVIDERS[provider]["provenance"]).is_file():
            raise LookupError("This observation has no archive frames to preview.")
        _, files, _ = frame_index(root, provider)
        if not 0 <= frame < len(files):
            raise LookupError("Frame not found")
        image = _image_preview(_frame(root, files[frame]), max_size=512)
        return JSONResponse({**image, "index": frame}, headers={"Cache-Control": "private, no-store"})
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.get("/jobs/{job_id}/browser-source")
def export_browser_source(job_id: UUID, _auth: Auth, disk: bool = False, frame: int | None = None, source_sha256: str | None = None, metadata_only: bool = False, prepare_only: bool = False):
    job = store.get(str(job_id))
    if job is None:
        raise HTTPException(status_code=404, detail="Observation not found")
    from .browser_source import browser_source, SourceUnavailableError
    root = _safe_child(store.path.parent, str(job_id))
    importing = False
    if prepare_only and job.state in (JobState.QUEUED, JobState.RUNNING) and job.progress < 19:
        from .browser_import import status as import_status
        try:
            importing = import_status(root, job.state.value)["complete"]
        except (OSError, ValueError, KeyError):
            pass
    if not importing and (job.state not in (JobState.READY, JobState.FAILED, JobState.CANCELLED) or executions.active(str(job_id))):
        raise HTTPException(status_code=409, detail="Wait for inspection to finish before opening browser execution.")
    if input_retention.status(root)["expired"]:
        raise HTTPException(status_code=410, detail="Restore this observation's inputs before opening browser execution.")
    #preparation only touches disposable caches
    for manager in (plate_solver, comparison_suggester, diagnostics):
        with manager.lock:
            paths = [*manager.tasks, *getattr(manager, "catalog_tasks", {})]
            if any(path.parent.resolve() == root for path in paths):
                raise HTTPException(status_code=409, detail="Stop server star analysis before moving this observation to the browser.")
    data = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", "/data")).resolve(), str(job_id))
    try:
        from .archive_providers import PROVIDERS, provider_for_root
        provider = provider_for_root(root)
        if provider or (root / "microobservatory-source.json").is_file():
            input_retention.touch(root)
        if disk and provider and (root / "dataset" / PROVIDERS[provider]["provenance"]).is_file():
            from .browser_lco_inputs import directory_source, input_file
            if frame is not None:
                original, record = input_file(root, frame, source_sha256 or '', provider=provider)
                return _BrowserFrameResponse(original, media_type='application/fits', stat_result=original.stat(),
                    headers={'X-Browser-Source-Sha256': record['sha256'], 'Cache-Control': 'private, no-store'})
            descriptor = directory_source(root, provider=provider)
            return JSONResponse(descriptor, headers={'X-Browser-Source-Sha256': descriptor['source_sha256'],
                'X-Browser-Source-Size': str(descriptor['source_size']), 'Cache-Control': 'private, no-store'})
        if frame is not None:
            raise ValueError('This observation does not have individually downloadable originals.')
        source, checksum, temporary = browser_source(root, data)
    except SourceUnavailableError as error:
        from .archive_providers import MANIFESTS as ARCHIVE_MANIFESTS
        if any((root / name).is_file() for name in (MANIFEST, *ARCHIVE_MANIFESTS)):
            reason = job.error or "The archive import did not finish."
            raise HTTPException(status_code=409, detail=f"{reason} Retry the archive import to download its original frames.") from error
        raise HTTPException(status_code=409, detail=str(error)) from error
    except OverflowError as error:
        raise HTTPException(status_code=413, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if metadata_only:
        size = source.stat().st_size
        if temporary is not None:
            temporary.cleanup()
        return JSONResponse({"cached": True}, headers={"X-Browser-Source-Sha256": checksum,
                            "X-Browser-Source-Size": str(size), "Cache-Control": "private, no-store"})
    return FileResponse(source, media_type="text/plain" if source.suffix == ".txt" else "application/zip",
        stat_result=source.stat(), headers={"X-Browser-Source-Sha256": checksum, "Cache-Control": "private, no-store"},
        background=BackgroundTask(temporary.cleanup) if temporary is not None else None)


@app.post("/jobs/{job_id}/import-local")
def import_local_result(job_id: UUID, request: LocalResultRequest, _: Auth):
    from .local_results import import_bundle
    job = str(job_id)
    if request.archive_path != f"{job}/local-{request.attempt}.zip":
        raise HTTPException(status_code=422, detail="Local result path does not match the observation.")
    with job_lock:
        if executions.active(job):
            raise HTTPException(status_code=409, detail="This observation is still running on the server.")
        archive = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", "/data")), request.archive_path)
        root = _safe_child(store.path.parent, job)
        try:
            result = import_bundle(archive, root, job_id=job, attempt=request.attempt,
                                   source_sha256=request.source_sha256, observer_code=request.observer_code)
        except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        status = store.get(job)
        if status is None:
            store.create(ReductionStatus(job_id=job, state=JobState.SUCCEEDED, progress=100, message="Local reduction complete"))
        store.update(job, state=JobState.SUCCEEDED, progress=100, message="Local reduction complete",
                     target=result.metadata.target, telescope=result.metadata.telescope, observed_at=result.metadata.observed_at,
                     frame_count=result.metadata.frame_count, artifacts=result.artifacts, quality=result.quality, error=None)
        return result.model_dump(mode="json")


def observation_review(job_id: str) -> dict:
    status = store.get(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), job_id)
    if input_retention.status(root)["expired"]:
        raise HTTPException(status_code=410, detail="These inputs are no longer stored. Restore the data to continue.")
    touch_cache(root)
    path = root / "observation-review.json"
    if not path.exists() and status.state == JobState.READY:
        inspect_observation(ReductionRequest(job_id=job_id, archive_path=f"{job_id}/input.zip"))
    if not path.exists():
        raise HTTPException(status_code=409, detail="The observation is not ready for review.")
    return color_review(root / "dataset", refresh_review_settings(root / "dataset", json.loads(path.read_text(encoding="utf-8"))))


def standard_filters() -> list[str]:
    from .reduction_filters import standard_passbands
    return sorted(standard_passbands())


@app.post("/jobs/{job_id}/diagnostics")
def start_diagnostics(job_id: UUID, request: ComparisonDiagnosticsRequest, _: Auth):
    with job_lock:
        dataset, _ = aid_context(job_id, request.reference_file, request.revision)
        try:
            return diagnostics.start(dataset, request)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/jobs/{job_id}/diagnostics/stop")
def stop_diagnostics(job_id: UUID, request: ComparisonDiagnosticsRequest, _: Auth):
    with job_lock:
        dataset, _ = aid_context(job_id, request.reference_file, request.revision)
        diagnostics.cancel_all(dataset)
        return {"state": "cancelled", "message": "Comparison check stopped"}


@app.post("/jobs/{job_id}/diagnostics/status")
def diagnostics_status(job_id: UUID, request: ComparisonDiagnosticsRequest, _: Auth):
    with job_lock:
        dataset, _ = aid_context(job_id, request.reference_file, request.revision)
        try:
            return diagnostics.status(dataset, request)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/jobs/{job_id}/diagnostics")
def get_diagnostics(job_id: UUID, _: Auth, selection: str):
    if len(selection) > 160_000:
        raise HTTPException(status_code=413, detail="Diagnostics request is too large")
    try:
        request = ComparisonDiagnosticsRequest.model_validate_json(selection)
        dataset, _ = aid_context(job_id, request.reference_file, request.revision)
        return diagnostics.status(dataset, request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def workspace_busy(job_id, *, include_frame_preparation=True):
    root = store.path.parent / str(job_id)
    if executions.active(str(job_id)):
        return True
    managers = (plate_solver, comparison_suggester, diagnostics)
    if include_frame_preparation:
        managers = (frame_preparation, *managers)
    for manager in managers:
        with manager.lock:
            if any(path.parent in (root, root.parent / f"browser-solve-{job_id}") for path in [*manager.tasks, *getattr(manager, "catalog_tasks", {})]):
                return True
    return False


@app.get("/jobs/{job_id}/workspace")
def get_workspace(job_id: UUID, _: Auth):
    from .execution_workspace import export_workspace
    from .browser_source import source_inputs
    root = store.path.parent / str(job_id)
    busy = workspace_busy(job_id, include_frame_preparation=False)
    source_available = False
    try:
        original, files = source_inputs(root, Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", "/data")) / str(job_id))
        source_available = bool(original or files)
    except (OSError, ValueError):
        pass
    state = export_workspace(root) if not busy and not input_retention.status(root)["expired"] and (root / "observation-review.json").is_file() else None
    retention = input_retention.status(root)
    return {"busy": busy, "source_available": source_available and not retention["expired"], "workspace": state,
            "source_restore": retention['restore'] if retention['expired'] else None}


@app.post("/jobs/{job_id}/workspace")
def accept_workspace(job_id: UUID, _: Auth, payload: dict = Body(...)):
    from .execution_workspace import import_workspace, write_json, MAX_STATE_BYTES
    if len(json.dumps(payload)) > MAX_STATE_BYTES + 4096:
        raise HTTPException(status_code=413, detail="The workspace transfer is too large.")
    job = str(job_id)
    root = store.path.parent / job
    if input_retention.status(root)['expired'] and input_retention.status(root)['restore'] == 'archive':
        #restore is inspection not reduction
        account = payload.get('account')
        status = queue_input_restore(job, payload.get('observer_code'), payload.get('workspace'),
                                     account=account if isinstance(account, str) and ACCOUNT.fullmatch(account) else "")
        return {'status': status.model_dump(mode='json')}
    with job_lock:
        current = store.get(job)
        if workspace_busy(job, include_frame_preparation=False) or current and current.state in (JobState.RUNNING, JobState.QUEUED):
            raise HTTPException(status_code=409, detail="Wait for the active operation to finish before switching execution.")
        if current and current.state == JobState.SUCCEEDED:
            return {"status": current.model_dump(mode="json")}
        if input_retention.status(root)["expired"]:
            raise HTTPException(status_code=410, detail="Restore this observation's inputs before switching execution.")
        try:
            if (root / "observation-review.json").is_file() or (root / "report-review.json").is_file():
                if payload.get("workspace") and (root / "observation-review.json").is_file():
                    import_workspace(root, payload["workspace"])
                if current and current.state in (JobState.FAILED, JobState.CANCELLED):
                    current = store.return_to_review(job)
                return {"status": (current or ReductionStatus(job_id=job, state=JobState.READY, progress=18, message="Ready for review")).model_dump(mode="json")}
            source = Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", "/data")) / job
            archive = next((path for path in (source / "input.zip", source / "input.txt") if path.is_file()), None)
            if archive is None:
                raise HTTPException(status_code=409, detail="Transfer the original input before choosing Server.")
            request = ReductionRequest(job_id=job, archive_path=f"{job}/{archive.name}", observer_code=payload.get("observer_code"), inspect_only=True)
            root.mkdir(parents=True, exist_ok=True)
            if payload.get("workspace"):
                write_json(root / "execution-handoff.json", payload["workspace"])
            queued = ReductionStatus(job_id=job, state=JobState.QUEUED, progress=1, message="Opening observation on the server")
            if current is None:
                store.create(queued)
            else:
                queued = store.update(job, state=JobState.QUEUED, progress=1, message=queued.message, error=None)
            submit_job(job, _inspect_job, request, executor=import_executor, previous=current)
            return {"status": queued.model_dump(mode="json")}
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from None


@app.post("/jobs/{job_id}/reopen", response_model=ReductionStatus)
def reopen_job(job_id: UUID, _: Auth) -> ReductionStatus:
    """reopen finished observation with saved settings"""
    require_open()
    job = str(job_id)
    root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), job)
    with job_lock:
        current = store.get(job)
        if current is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if current.state != JobState.SUCCEEDED or workspace_busy(job):
            raise HTTPException(status_code=409, detail="Only a finished observation can be run again.")
        if not (root / "observation-review.json").is_file():
            raise HTTPException(status_code=409, detail="This observation has no frames to run again.")
        if input_retention.status(root)["expired"]:
            raise HTTPException(status_code=410, detail="The frames for this observation are no longer stored. Import the night again.")
        status = store.reopen(job)
        if status.state != JobState.READY:
            raise HTTPException(status_code=409, detail="Only a finished observation can be run again.")
        return status


@app.get("/jobs/{job_id}/review")
def get_review(job_id: UUID, _: Auth, prepare: bool = True, handoff: bool = False) -> dict:
    review = observation_review(str(job_id))
    revision = review_revision(review)
    root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), str(job_id))
    with preview_lock:
        review = add_cached_frame_warnings(root / "dataset", review, revision)
    if prepare:
        preparation = frame_preparation.start(root / "dataset", review, revision)
        review = frame_preparation.enrich(review, preparation)
    from .archive_providers import archive_dataset, calibrated_dataset
    review["excluded_frames"] = load_exclusions(root, review, revision)
    #transfer choices without regenerating calibration reports
    if handoff and not prepare and "settings" in review and archive_dataset(root / "dataset") in {"noirlab", "eso"}:
        return {"revision": revision, "frames": review["frames"], "excluded_frames": review["excluded_frames"],
                "settings": review["settings"], "settings_sources": review.get("settings_sources", {})}
    review["on_demand_calibration"] = calibrated_dataset(root / "dataset")
    retained = [frame for frame in review["frames"] if frame["path"] not in review["excluded_frames"] and not frame["error"]]
    review["calibration_review"] = calibration_review(root / "dataset", retained)
    review["calibrations"] = {kind: count > 0 for kind, count in review["calibration_review"]["counts"].items()}
    review["minimum_fit_frames"] = MINIMUM_FIT_FRAMES
    review["revision"] = revision
    #offer last run choices when no draft
    try:
        previous = json.loads((root / "reduction-selection.json").read_text())
        if isinstance(previous, dict):
            review["previous_selection"] = previous
    except (OSError, ValueError):
        pass
    review["filters"] = standard_filters()
    from .reduction_filters import standard_passbands
    review["filter_passbands"] = standard_passbands()
    return review


@app.get("/jobs/{job_id}/review/preparation")
def preparation_status(job_id: UUID, _: Auth, revision: str):
    review = observation_review(str(job_id))
    if revision != review_revision(review):
        raise HTTPException(status_code=409, detail="The observation changed. Reload its review.")
    root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), str(job_id))
    return frame_preparation.status(root / "dataset", revision)


@app.post("/jobs/{job_id}/review/preparation")
def retry_preparation(job_id: UUID, _: Auth, revision: str):
    review = observation_review(str(job_id))
    if revision != review_revision(review):
        raise HTTPException(status_code=409, detail="The observation changed. Reload its review.")
    root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), str(job_id))
    return frame_preparation.start(root / "dataset", review, revision, retry=True)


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
        root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), job)
        try:
            paths = save_exclusions(root, review, request.revision, request.excluded_frames)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        review["calibration_review"] = calibration_review(root / "dataset", [frame for frame in review["frames"] if frame["path"] not in paths and not frame["error"]])
        return {"excluded_frames": paths, "calibration_review": review["calibration_review"],
                "calibrations": {kind: count > 0 for kind, count in review["calibration_review"]["counts"].items()}}


@app.get("/jobs/{job_id}/frames/{index}")
def get_frame(job_id: UUID, index: int, _: Auth, view: Literal["uploaded", "calibrated"] = "uploaded",
              resolution: Literal["full", "preview"] = "full", pixel_encoding: Literal["float64", "lossless"] = "float64"):
    with preview_lock:
        job = str(job_id)
        review = observation_review(job)
        if index < 0 or index >= len(review["frames"]):
            raise HTTPException(status_code=404, detail="Frame not found")
        frame = review["frames"][index]
        if frame["error"]:
            raise HTTPException(status_code=422, detail="This frame cannot be previewed.")
        root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), job)
        preview_options = {"max_size": 512} if resolution == "preview" else {"lossless_full": True} if pixel_encoding == "lossless" else {}
        try:
            context = reference_context(root / "dataset", frame["path"], review=review)
            if view == "calibrated":
                status = frame_preparation.status(root / "dataset", context["revision"], reference_file=frame["path"])
                info = status.get("frames", {}).get(frame["path"])
                from .archive_providers import calibrated_dataset
                if not info and not calibrated_dataset(root / "dataset"):
                    raise HTTPException(status_code=409, detail="This frame is still being prepared.")
                if not info:
                    payload = calibrated_selection_preview(root / "dataset", context, **preview_options)
                elif info.get("calibration_error"):
                    payload = frame_pixels(root / "dataset", context, **preview_options)
                    payload["calibration"].update(applied=[], error=info["calibration_error"])
                elif info["view"] == "uploaded":
                    payload = frame_pixels(root / "dataset", context, **preview_options)
                    payload["calibration"] = info["calibration"]
                else:
                    payload = calibrated_selection_preview(root / "dataset", context, prepared=info["calibration"], **preview_options)
                payload["preview_view"] = info["view"] if info else "calibrated"
                if status["state"] == "idle":
                    frame_preparation.start(root / "dataset", review, context["revision"])
                return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})
            return JSONResponse(frame_pixels(root / "dataset", context, **preview_options),
                                headers={"Cache-Control": "private, no-store"})
        except StorageFullError as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


def aid_context(job_id: UUID, reference_file: str, revision: str) -> tuple[Path, dict]:
    job = str(job_id)
    status = store.get(job)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if status.state != JobState.READY or executions.active(job):
        raise HTTPException(status_code=409, detail="Image aids are available before starting EXOTIC.")
    observation_review(job)
    dataset = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), job) / "dataset"
    try:
        return dataset, reference_context(dataset, reference_file, revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/jobs/{job_id}/selection/target-check")
def target_check(job_id: UUID, request: TargetCheckRequest, _: Auth) -> dict:
    dataset, _ = aid_context(job_id, request.reference_file, request.revision)
    from .exotic_reduction import reference_target_check, TargetCheckBusy
    try:
        return reference_target_check(dataset, request.reference_file, request.target, request.revision)
    except TargetCheckBusy:
        return JSONResponse({"retry": True}, status_code=409)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/jobs/{job_id}/selection/calibrate")
def calibrate_preview(job_id: UUID, request: ReferenceAidRequest, _: Auth) -> dict:
    dataset, context = aid_context(job_id, request.reference_file, request.revision)
    try:
        with preview_lock:
            return calibrated_selection_preview(dataset, context)
    except StorageFullError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.api_route("/browser/jobs/{job_id}/solve", methods=["GET", "POST", "DELETE"])
async def browser_solve(job_id: UUID, request: Request, _: Auth, context: str) -> dict:
    try:
        if len(context) > 4096:
            raise ValueError
        parsed = browser_plate_solve.BrowserSolveRequest.model_validate_json(context)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid browser plate-solving context.") from None
    try:
        if request.method == "GET":
            result = await asyncio.to_thread(browser_plate_solve.status, job_id, parsed)
        elif request.method == "DELETE":
            result = await asyncio.to_thread(browser_plate_solve.cancel, job_id, parsed)
        else:
            if request.headers.get("content-type") != "application/fits":
                raise HTTPException(status_code=415, detail="Send one reference FITS image.")
            content = bytearray()
            async for chunk in request.stream():
                if len(content) + len(chunk) > browser_plate_solve.MAX_IMAGE_BYTES:
                    raise HTTPException(status_code=413, detail="The reference frame exceeds the plate-solving limit.")
                content.extend(chunk)
            require_capacity(len(content) * 3)
            result = await asyncio.to_thread(browser_plate_solve.start, job_id, parsed, bytes(content))
        return JSONResponse(result, headers={"Cache-Control": "private, no-store"})
    except StorageFullError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@app.get("/jobs/{job_id}/selection/solve")
def solve_status(job_id: UUID, _: Auth, reference_file: str, revision: str, planet_name: PlanetName) -> dict:
    dataset, context = aid_context(job_id, reference_file, revision)
    return plate_solver.status(dataset, context, planet_name=planet_name)


@app.post("/jobs/{job_id}/selection/catalog", status_code=202)
def retry_catalog(job_id: UUID, request: CatalogRetryRequest, _: Auth) -> dict:
    dataset, context = aid_context(job_id, request.reference_file, request.revision)
    try:
        return plate_solver.retry_catalog(dataset, context, planet_name=request.planet_name)
    except StorageFullError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/jobs/{job_id}/selection/solve", status_code=202)
def solve_reference(job_id: UUID, request: PlateSolveRequest, _: Auth) -> dict:
    dataset, context = aid_context(job_id, request.reference_file, request.revision)
    try:
        with preview_lock:
            return plate_solver.start(dataset, calibrated=request.calibrated, planet_name=request.planet_name,
                                      api_key=request.api_key, reference=context, solver=request.solver, force=request.force)
    except StorageFullError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/jobs/{job_id}/selection/suggestions", status_code=202)
def suggest_comparisons(job_id: UUID, request: ComparisonSuggestionRequest, _: Auth) -> dict:
    dataset, context = aid_context(job_id, request.reference_file, request.revision)
    try:
        with preview_lock:
            return comparison_suggester.start(dataset, context, request)
    except StorageFullError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/jobs/{job_id}/selection/suggestions")
def comparison_status(job_id: UUID, _: Auth, reference_file: str, revision: str, planet_name: PlanetName,
                      target_x: Annotated[int, Field(ge=0)], target_y: Annotated[int, Field(ge=0)],
                      filter_name: Annotated[str, Field(min_length=1, max_length=80)], calibrated: bool = False,
                      method: Literal["aavso", "gaia", "hybrid"] = "hybrid", spread_frames: bool = False) -> dict:
    dataset, context = aid_context(job_id, reference_file, revision)
    request = ComparisonSuggestionRequest(reference_file=reference_file, revision=revision, planet_name=planet_name,
        target=(target_x, target_y), filter_name=filter_name, calibrated=calibrated, method=method, spread_frames=spread_frames)
    try:
        return comparison_suggester.status(dataset, context, request)
    except StorageFullError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.delete("/jobs/{job_id}/selection/solve")
def stop_solve(job_id: UUID, _: Auth, reference_file: str, revision: str, planet_name: PlanetName) -> dict:
    dataset, context = aid_context(job_id, reference_file, revision)
    return plate_solver.cancel(dataset, context, planet_name=planet_name)


def _run_job(request: ReductionRequest, cancelled: Event) -> None:
    if cancelled.is_set():
        return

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
        archive_reduction_log(_safe_child(store.path.parent, request.job_id))
        store.update(request.job_id, state=JobState.RUNNING, progress=3,
                     message="Preparing observation", error=None)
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
        try:
            remove_science_input(_safe_child(store.path.parent, request.job_id))
        except OSError:
            logging.getLogger(__name__).exception("Could not remove completed reduction inputs")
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
        logging.getLogger(__name__).exception("Unexpected reduction failure for %s", request.job_id)
        store.update(
            request.job_id,
            state=JobState.FAILED,
            message="Reduction failed",
            error=f"Unexpected worker error: {type(exc).__name__}: {exc}",
        )
    finally:
        input_retention.touch(_safe_child(store.path.parent, request.job_id))


def _inspect_job(request: ReductionRequest, cancelled: Event) -> None:
    if cancelled.is_set():
        return
    store.update(
        request.job_id,
        state=JobState.RUNNING,
        progress=3,
        message="Inspecting observation",
        error=None,
    )
    try:
        root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), request.job_id)
        restoring = input_retention.status(root)["expired"]
        old_review = json.loads((root / "input-restore-review.json").read_text()) if restoring and (root / "input-restore-review.json").is_file() else None
        previous = json.loads((root / "input-restore-state.json").read_text()) if restoring and (root / "input-restore-state.json").is_file() else {}
        if not restoring:
            input_retention.touch(root)
        from .archive_downloads import import_progress
        from .lco_resources import import_budget
        report = import_progress(lambda progress, message: store.update(request.job_id, progress=progress, message=message), cancelled)
        import_archive(root, report, cancelled)
        with import_budget(root):
            lco_headers = import_lco(root, report, cancelled)
            liverpool_checks = import_liverpool(root, report, cancelled)
            raw_checks = raw_archives.import_archive(root, report, cancelled)
        if (root / MANIFEST).is_file() or any((root / name).is_file() for name in input_retention.MANIFESTS):
            store.update(request.job_id, progress=16, message="Inspecting imported FITS")
        def inspection_progress(fraction, message):
            check_cancelled(cancelled)
            store.update(request.job_id, progress=16 + int(2 * fraction), message=message)
        metadata = inspect_observation(request, cancelled=cancelled, inspection_progress=inspection_progress,
                                       lco_headers=lco_headers, raw_checks=raw_checks or liverpool_checks)
        check_cancelled(cancelled)
        if restoring:
            input_retention.finish_restore(root, old_review)
        else:
            input_retention.touch(root)
        pending = root / "execution-handoff.json"
        if pending.is_file():
            from .execution_workspace import import_workspace
            import_workspace(root, json.loads(pending.read_text()))
            pending.unlink()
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
        if previous.get("state") == "succeeded":
            store.update(request.job_id, state=JobState.SUCCEEDED, progress=100, message=previous["message"],
                         artifacts=previous.get("artifacts", []), quality=previous.get("quality"), error=None)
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
        logging.getLogger(__name__).exception("Unexpected inspection failure for %s", request.job_id)
        store.update(
            request.job_id,
            state=JobState.FAILED,
            message="Inspection failed",
            error=f"Unexpected worker error: {type(exc).__name__}: {exc}",
        )
    finally:
        input_retention.touch(_safe_child(store.path.parent, request.job_id))


@app.post("/storage/cleanup")
def clean_storage(_: Auth):
    return cleanup_storage()


@app.post("/jobs/{job_id}/submitted-inputs")
def expire_submitted_inputs(job_id: UUID, receipt_url: Annotated[str, Body(embed=True)], _: Auth):
    with job_lock:
        job = str(job_id)
        status = store.get(job)
        if status is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if status.state != JobState.SUCCEEDED or executions.active(job):
            raise HTTPException(status_code=409, detail="Only completed, submitted reductions can release their FITS inputs")
        root = store.path.parent / job
        if root.is_symlink() or not root.is_dir():
            raise HTTPException(status_code=409, detail="Observation files are unavailable")
        try:
            if (root / "lco-source.json").is_file() and not (root / "submitted-input-retention.json").exists():
                from .observing_setup import refresh_lco_setup
                with preview_lock:
                    refresh_lco_setup(root)
            if not mark_submitted(root, receipt_url):
                return {"status": "already requested"}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    #busy workers defer deletion to maintenance
    return cleanup_storage()


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "exoplanet-world-worker", "status": "ok"}


@app.get("/microobservatory")
def browse_microobservatory(_: Auth):
    try:
        return microobservatory.listing()
    except ValueError as exc:
        #keep upstream outages out of gateway errors
        from .microobservatory import DIRECTORY
        return {"available": False, "runs": [], "fetched_at": None,
                "source_url": DIRECTORY, "unavailable_reason": str(exc)}


@app.get("/liverpool")
def browse_liverpool(_: Auth, target: str, night: str, instrument: str, selected: str = ""):
    try:
        return liverpool.listing(target, night, instrument, selected=selected)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.get("/liverpool/recent")
def browse_recent_liverpool(_: Auth):
    try:
        return liverpool_recent.listing()
    except ValueError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.get("/archives/{provider}")
def browse_raw_archive(_: Auth, provider: str, target: str, night: str, instrument: str, telescope: str = "", selected: str = ""):
    fields = {"target": target, "night": night, "instrument": instrument, **({"telescope": telescope} if telescope else {})}
    try:
        return raw_archives.listing(provider, fields, selected)
    except ValueError as error:
        #outage means try later
        raise HTTPException(status_code=503 if raw_archives.unavailable(error) else 422, detail=str(error)) from error


@app.get("/archives/{provider}/recent")
def browse_recent_raw_archive(_: Auth, provider: str):
    try:
        return raw_archives.recent(provider).listing()
    except ValueError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.get("/aavso/record-count")
def aavso_records(_: Auth, seen: int | None = None):
    return aavso_record_count.summary(seen=seen)


@app.get("/finder-chart")
def finder_chart(_: Auth, planet_name: str, orientation: str | None = None, field: str | None = None):
    from .finder_chart_image import FinderChartTargetError, FinderChartUnavailable, finder_chart_png
    try:
        image = finder_chart_png(planet_name, store.path.parent / "finder-charts", orientation, field)
    except FinderChartTargetError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except FinderChartUnavailable as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return Response(image, media_type="image/png")


@app.get("/nasa-ps")
def saved_nasa_catalog(_: Auth):
    from . import nasa_snapshot
    saved = nasa_snapshot.saved(nasa_snapshot.folder(store.path.parent))
    if saved is None:
        raise HTTPException(status_code=404, detail="No saved NASA catalog is available.")
    path, metadata = saved
    return FileResponse(path, media_type="text/csv", headers={
        "X-Exoplanet-World-Retrieved-At": repr(metadata["retrieved_at"]), "X-Exoplanet-World-Sha256": metadata["sha256"]})


@app.get("/lco")
def browse_lco(_: Auth, target: str, start: str = "", end: str = "", request_id: str = "", camera: str = "",
               filter: str = "", site: str = "", telescope_id: str = "", page: str = "", grouping: str = "", cached: bool = False, refresh: bool = False):
    try:
        if cached:
            search = dict(target=target, start=start, end=end, request_id=request_id, camera=camera,
                          filter=filter, site=site, telescope_id=telescope_id, page=page, grouping=grouping)
            return lco.cached_listing(**search) or recent_targets.search(**search)
        return lco.listing(target, start, end, request_id, camera=camera, filter=filter, site=site, telescope_id=telescope_id, page=page, grouping=grouping, refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/lco/recent")
def browse_recent_lco(_: Auth, refresh: bool = False, limit: int | None = None, view: str = "datasets",
                      status: str = "all", search: str = "", sort: str = "newest", minimum_frames: int = 5,
                      maximum_frames: int | None = None, ids: str | None = None, cached_only: bool = False):
    try:
        listing = recent_targets.listing(refresh=refresh, limit=limit, view=view, status=status, search=search,
                                         sort=sort, minimum_frames=minimum_frames, maximum_frames=maximum_frames,
                                         ids=ids.split(",") if ids is not None else None, cached_only=cached_only, encoded=True)
        return Response(listing, media_type="application/json") if isinstance(listing, str) else listing
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/jobs/{job_id}/report")
def get_report_review(job_id: UUID, _: Auth):
    job = str(job_id)
    status = store.get(job)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if status.state != JobState.READY or executions.active(job):
        raise HTTPException(status_code=409, detail="The report is not ready for review")
    root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), job)
    if input_retention.status(root)["expired"]:
        raise HTTPException(status_code=410, detail="Upload the original report to restore this observation.")
    file = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", "/data")).resolve(), f"{job}/input.txt")
    try:
        return inspect_report(file, root)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/jobs/{job_id}/observing-setup")
def prepare_observing_setup(job_id: UUID, _: Auth):
    status = store.get(str(job_id))
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if status.state != JobState.SUCCEEDED or executions.active(str(job_id)):
        raise HTTPException(status_code=409, detail="Complete the reduction before preparing its observing setup.")
    root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), str(job_id))
    from .observing_setup import refresh_lco_setup
    try:
        with preview_lock:
            setup = refresh_lco_setup(root)
        return {"instrument": setup["instrument"], "telescope": setup["telescope"]}
    except (ValueError, OSError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="Could not read the original LCO observing setup. No results were submitted.") from exc


@app.post("/transit-model")
def published_transit_model(request: PublishedTransitRequest, _: Auth):
    #parse scientific values only no fit
    result = report_result(request.report, request.params, request.planet_name,
                           curve_from_text(request.curve, request.planet_name))
    nasa, error = nasa_parameters(request.planet_name, request.refresh) if request.catalog else (None, None)
    return {"nasa": nasa, "result": result, "nasaError": error}


@app.get("/jobs/{job_id}/transit-model")
def transit_model(job_id: UUID, _: Auth, planet_name: PlanetName, refresh: bool = False, catalog: bool = True):
    status = store.get(str(job_id))
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), str(job_id))
    with job_lock:
        result = saved_result(root, planet_name) if status.state == JobState.SUCCEEDED else None
    nasa, error = nasa_parameters(planet_name, refresh) if catalog else (None, None)
    #keep old geometry fields for open tabs
    geometry = {key: nasa["parameters"].get(key) if nasa else None for key in ("radiusRatio", "scaledAxis", "inclination")}
    return {**{key: value["value"] if value else None for key, value in geometry.items()},
            "nasa": nasa, "result": result, "nasaError": error}


@app.post("/jobs/{job_id}/refit", response_model=ReductionStatus, status_code=202)
def start_refit(job_id: UUID, request: StartRefitRequest, _: Auth):
    require_open()
    require_capacity(128 * 1024**2)
    job = str(job_id)
    with job_lock:
        if input_retention.status(store.path.parent / job)["expired"]:
            raise HTTPException(status_code=410, detail="Upload the original report to restore this observation.")
        status = store.get(job)
        if status is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if status.state != JobState.READY or executions.active(job):
            raise HTTPException(status_code=409, detail="The report is not ready to run")
        file = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", "/data")).resolve(), f"{job}/input.txt")
        try:
            parsed = parse_report(file)
            if parsed["revision"] != request.settings.revision:
                raise ValueError("The report changed. Reload its review")
            if parsed["observer_code"] != request.observer_code:
                raise ValueError("Sign into the AAVSO account matching this report's observer code")
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        queued = store.update(job, state=JobState.QUEUED, progress=19, message="Queued for EXOTIC report refit", error=None)
        submit_job(job, _run_job, ReductionRequest(job_id=job, archive_path=f"{job}/input.txt", observer_code=request.observer_code, refit=request.settings.model_dump()), previous=status)
        return queued


@app.get("/jobs/{job_id}/refit-filter")
def filter_refit_review(job_id: UUID, _: Auth, observer_code: str):
    status = store.get(str(job_id))
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if status.state != JobState.SUCCEEDED or executions.active(str(job_id)):
        raise HTTPException(status_code=409, detail="Finish the current reduction before refitting.")
    root = _safe_child(store.path.parent.resolve(), str(job_id))
    from .filter_refit import review_filter_refit
    try:
        with preview_lock:
            return review_filter_refit(root, observer_code)
    except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _run_filter_refit(request: ReductionRequest, cancelled: Event):
    if cancelled.is_set():
        return
    original = store.get(request.job_id)
    root = _safe_child(store.path.parent.resolve(), request.job_id)
    def progress(percent, message, _metadata):
        check_cancelled(cancelled)
        store.update(request.job_id, progress=percent, message=message)
    try:
        from .filter_refit import run_filter_refit
        archive_reduction_log(root)
        store.update(request.job_id, state=JobState.RUNNING, progress=20, message="Refitting saved light curve", error=None)
        metadata = ObservationMetadata(target=original.target, telescope=original.telescope, observed_at=original.observed_at,
                                       frame_count=original.frame_count, initialization_path=str(root / "inits.json"))
        result = run_filter_refit(root, request.observer_code, request.refit["revision"], metadata, progress, cancelled)
        if result.quality.comparison_star is None and original.quality:
            result.quality.comparison_star = original.quality.comparison_star
        store.update(request.job_id, state=JobState.SUCCEEDED, progress=100, message="Filter refit complete",
                     artifacts=result.artifacts, quality=result.quality, error=None)
    except ReductionCancelled:
        store.cancel(request.job_id)
    except Exception as exc:
        logging.getLogger(__name__).exception("Filter refit failed; original result retained")
        store.update(request.job_id, state=JobState.SUCCEEDED, progress=100,
                     message="Previous result retained", error=f"Filter refit failed: {exc}")


@app.post("/jobs/{job_id}/refit-filter", response_model=ReductionStatus, status_code=202)
def start_filter_refit(job_id: UUID, request: FilterRefitRequest, _: Auth):
    require_open()
    require_capacity(128 * 1024**2)
    job = str(job_id)
    with job_lock:
        review = filter_refit_review(job_id, _, request.observer_code)
        if not review["required"] or review["revision"] != request.revision:
            raise HTTPException(status_code=409, detail="The filter or saved result changed. Reload this observation.")
        previous = store.get(job)
        queued = store.update(job, state=JobState.QUEUED, progress=19, message="Queued for filter refit", error=None)
        submit_job(job, _run_filter_refit, ReductionRequest(job_id=job, archive_path=f"{job}/input.zip",
                          observer_code=request.observer_code, refit={"revision": request.revision}), previous=previous)
    return queued


@app.post("/jobs", response_model=ReductionStatus, status_code=202)
def create_job(request: ReductionRequest, _: Auth) -> ReductionStatus:
    require_open()
    selected = (request.microobservatory_run is not None or request.lco_run is not None or request.liverpool_run is not None
                or request.archive_run is not None)
    try:
        require_capacity(128 * 1024**2)
    except HTTPException as exc:
        if exc.status_code == 507 and selected and store.get(request.job_id) is None:
            raise HTTPException(status_code=503, detail=exc.detail, headers={"X-Archive-Retry": "capacity"}) from exc
        raise
    if input_retention.status(store.path.parent / request.job_id)["expired"]:
        return queue_input_restore(request.job_id, request.observer_code, account=request.account)
    status = ReductionStatus(
        job_id=request.job_id,
        state=JobState.QUEUED,
        progress=0,
        message="Queued",
    )
    manifest = None
    measured = None
    additional = None
    manifest_name = (raw_archives.MANIFESTS[request.archive_provider] if request.archive_run else LIVERPOOL_MANIFEST if request.liverpool_run
                     else LCO_MANIFEST if request.lco_run else MANIFEST)
    known = store.get(request.job_id)
    #supply manifest for failed unstarted job
    unstarted = (selected and known is not None and known.state == JobState.FAILED
                 and not any((store.path.parent / request.job_id / name).is_file() for name in input_retention.MANIFESTS))
    if selected and (known is None or unstarted):
        if not request.inspect_only:
            raise HTTPException(status_code=422, detail="Review the imported observation before running EXOTIC.")
        require_download_turn(request.account)
        if executions.count() >= 5:
            raise HTTPException(status_code=409, detail="The worker queue is full. Try importing in a moment.")
        #directory io must not hold control lock
        try:
            manifest = raw_archives.select(request.archive_provider, request.archive_run, request.archive_query) if request.archive_run else liverpool.select(request.liverpool_run, request.liverpool_query) if request.liverpool_run else lco.select(request.lco_run, request.lco_query) if request.lco_run else microobservatory.select(request.microobservatory_run)
        except ValueError as exc:
            from requests import RequestException
            from .liverpool import ArchiveUnavailable
            temporary = (raw_archives.unavailable(exc) or isinstance(exc, ArchiveUnavailable)
                         or isinstance(exc.__cause__, (RequestException, json.JSONDecodeError)))
            #only new selections have no job
            headers = {"X-Archive-Retry": "lookup"} if temporary and known is None else None
            raise HTTPException(status_code=503 if temporary else 422, detail=str(exc), headers=headers) from exc
        if known is None and request.microobservatory_run is None:
            first = liverpool.first_image(request.liverpool_run) if request.liverpool_run else None
            try:
                if request.lco_run:
                    pending = pending_import_bytes(store.path.parent.resolve())
                    first = lco.first_image(manifest, store.path.parent, pending)
                    measured = first
                additional = initial_import_bytes(manifest, first)
            except StorageFullError as exc:
                raise HTTPException(status_code=503, detail=str(exc), headers={"X-Archive-Retry": "capacity"}) from exc
    with job_lock:
        root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), request.job_id)
        importing = request.microobservatory_run is not None or request.lco_run is not None or request.liverpool_run is not None or request.archive_run is not None or any((root / name).is_file() for name in input_retention.MANIFESTS)
        if importing and (store.get(request.job_id) is None or manifest is not None):
            require_download_turn(request.account)
            if executions.count() >= 5:
                raise HTTPException(status_code=409, detail="The worker queue is full. Try importing in a moment.")
            if not request.inspect_only or manifest is None:
                raise HTTPException(status_code=422, detail="Select an archive observation before importing.")
            if additional is not None:
                #serialize admission with queued reservations
                try:
                    require_space(store.path.parent, additional + pending_import_bytes(root.parent))
                except StorageFullError as exc:
                    raise HTTPException(status_code=503, detail=str(exc), headers={"X-Archive-Retry": "capacity"}) from exc
            root.mkdir(parents=True, exist_ok=True)
            (root / manifest_name).write_text(json.dumps(manifest, indent=2))
        try:
            store.create(status)
        except ValueError as exc:
            existing = store.get(request.job_id)
            if existing is not None:
                if request.inspect_only and existing.state == JobState.FAILED:
                    if executions.active(request.job_id):
                        raise HTTPException(status_code=409, detail="This job is still stopping. Try again shortly.")
                    #retried downloads wait their turn too
                    if importing:
                        require_download_turn(request.account)
                    #retire old reduction output before rerun
                    archive_reduction_log(root)
                    queued = store.update(
                        request.job_id,
                        state=JobState.QUEUED,
                        progress=0,
                        message="Queued for inspection",
                        error=None,
                    )
                    submit_job(request.job_id, _inspect_job, request, executor=import_executor, previous=existing,
                               owner=request.account, manifest=manifest)
                    return queued
                return existing
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        submit_job(request.job_id, _inspect_job if request.inspect_only else _run_job, request,
                   executor=import_executor if request.inspect_only else None, owner=request.account, manifest=manifest, measured=measured)
    return status


@app.post("/jobs/{job_id}/run", response_model=ReductionStatus, status_code=202)
def start_job(job_id: str, request: StartReductionRequest, _: Auth) -> ReductionStatus:
    require_open()
    require_capacity(128 * 1024**2)
    from .planet_parameters import require_parameters
    try:
        require_parameters(request.selection.planet_name, request.selection.planetary_parameters)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    with job_lock:
        status = store.get(job_id)
        if status is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if status.state != JobState.READY or executions.active(job_id):
            raise HTTPException(status_code=409, detail="Job is not ready to run")
        try:
            review = observation_review(job_id)
            retained = validate_selection(request.selection, review["frames"])
            validate_frame_count(len(retained))
            dataset = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), job_id) / "dataset"
            patterns = {frame.get("bayer_pattern") for frame in retained}
            if len(patterns) != 1:
                raise ValueError("Retained science frames must have the same Bayer pattern or all be monochrome")
            if next(iter(patterns)) and not request.selection.green_channel_confirmed:
                raise ValueError("Confirm green-channel color-camera reduction and the filter before starting EXOTIC")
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
        diagnostics.cancel_all(dataset)
        submit_job(job_id, _run_job, reduction, previous=status)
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
    root = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), job)
    if (root / "observation-review.json").exists():
        plate_solver.cancel_all(root / "dataset")
        comparison_suggester.cancel_all(root / "dataset")
        diagnostics.cancel_all(root / "dataset")
    return status


@app.post("/jobs/{job_id}/stop-and-edit", response_model=ReductionStatus)
def stop_and_edit_job(job_id: UUID, _: Auth) -> ReductionStatus:
    job = str(job_id)
    cancel_job(job_id, _)
    #keep cancel until old execution exits
    if not executions.cancel(job):
        raise HTTPException(status_code=409, detail="EXOTIC is still stopping. Try again shortly.")
    with job_lock:
        if executions.active(job):
            raise HTTPException(status_code=409, detail="EXOTIC is still stopping. Try again shortly.")
        return store.return_to_review(job)


#waits total less than site timeout
DELETE_WAITS = (8, 3)
DELETE_BUSY = "The server is busy. Try deleting it again in a moment."


@app.delete("/jobs/{job_id}", status_code=204, response_model=None)
def delete_upload(job_id: UUID, _: Auth) -> None:
    job = str(job_id)
    with ExitStack() as held:
        for lock, wait in zip((job_lock, preview_lock), DELETE_WAITS):
            if not lock.acquire(timeout=wait):
                raise HTTPException(status_code=503, detail=DELETE_BUSY)
            held.callback(lock.release)
        status = store.get(job)
        if executions.active(job):
            raise HTTPException(status_code=409, detail="The reduction is still stopping. Try deleting it again shortly.")
        job_path = _safe_child(Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve(), job)
        if status is not None and status.state not in {JobState.READY, JobState.FAILED, JobState.CANCELLED, JobState.SUCCEEDED}:
            raise HTTPException(status_code=409, detail="Cancel the active reduction before deleting it.")
        frame_preparation.cancel(job_path / "dataset")
        if job_path.exists():
            plate_solver.cancel_all(job_path / "dataset")
            comparison_suggester.cancel_all(job_path / "dataset")
            diagnostics.cancel_all(job_path / "dataset")
            #moved out now files removed after locks
            removal.remove(job_path)
        store.delete_upload(job)


@app.post("/jobs/{job_id}/package")
def refresh_package(job_id: UUID, _: Auth) -> dict:
    return prepare_result_files(job_id, create_zip=True)


@app.post("/jobs/{job_id}/submission-files")
def prepare_submission_files(job_id: UUID, _: Auth, receipt_check: Annotated[bool, Body(embed=True)] = False) -> dict:
    return prepare_result_files(job_id, create_zip=False, for_submission=not receipt_check)


def prepare_result_files(job_id: UUID, *, create_zip: bool, for_submission: bool = False) -> dict:
    job = str(job_id)
    with job_lock:
        status = store.get(job)
        if status is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if status.state != JobState.SUCCEEDED or executions.active(job):
            raise HTTPException(status_code=409, detail="Finish the reduction before downloading its package.")
        root = _safe_child(store.path.parent.resolve(), job)
        from .runner import _create_submission_package, _validate_exotic_output, _artifacts
        try:
            #preserve downloads and receipt checks
            _validate_exotic_output(root / "output", for_submission=for_submission, check_alignment=for_submission)
            if not create_zip:
                return {"ready": True}
            _create_submission_package(root / "output")
            store.update(job, artifacts=_artifacts(root))
        except (OSError, ValueError, RuntimeError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {"bytes": (root / "submission.zip").stat().st_size}


@app.get("/jobs/{job_id}", response_model=ReductionStatus)
def get_job(job_id: str, _: Auth) -> ReductionStatus:
    status = store.get(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if status.state == JobState.SUCCEEDED and status.message == "Filter refit complete":
        from .filter_refit import restore_filter_refit_field
        from .runner import _artifacts
        with job_lock:
            if not executions.active(job_id):
                root = _safe_child(store.path.parent.resolve(), job_id)
                try:
                    if not (root / "results.zip").exists() and restore_filter_refit_field(root):
                        status = store.update(job_id, artifacts=_artifacts(root))
                except (OSError, ValueError, KeyError, TypeError):
                    logging.getLogger(__name__).exception("Could not restore preserved filter-refit field images")
    return status
