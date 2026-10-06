from __future__ import annotations

import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, SecretStr
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from playwright.async_api import Error as PlaywrightError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .automation import SubmissionError, artifact_path, submit_form, submit_to_aavso, MAX_REPORT_BYTES, MAX_IMAGE_BYTES, MAX_TOTAL_BYTES
from .browser import BrowserSessions
from .connections import AavsoConnections
from .setup import ensure_observing_setup, setup_for_job
from .models import SubmissionProgress, SubmissionRequest, SubmissionResponse, SubmissionStatus
from .progress import ProgressStore

browser_sessions = BrowserSessions()
connections = AavsoConnections(browser_sessions, Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    await connections.close()
    await browser_sessions.close()


app = FastAPI(
    title="Exoplanet World AAVSO Submitter",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["submission", "localhost", "127.0.0.1"],
)

submission_lock = asyncio.Semaphore(1)
submission_progress = ProgressStore()


def set_progress(job_id: UUID, percent: int, message: str, *, active: bool = True) -> None:
    submission_progress.set(job_id, percent, message, active=active)


def authorize(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = os.environ.get("EXORELAY_SUBMISSION_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Submission authentication is not configured")
    supplied = authorization.removeprefix("Bearer ") if authorization else ""
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Submission authentication failed")


Auth = Annotated[None, Depends(authorize)]


class ConnectionCreate(BaseModel):
    owner_id: UUID
    expected_code: str | None = Field(default=None, max_length=16)
    username: str = Field(min_length=1, max_length=320)
    password: SecretStr = Field(min_length=1, max_length=1024, repr=False)
    remember_login: bool = False
    job_id: UUID | None = None


class ConnectionPrepare(BaseModel):
    owner_id: UUID
    job_id: UUID | None = None


class ConnectionClaim(BaseModel):
    owner_id: UUID
    user_id: UUID
    observer_code: str = Field(min_length=2, max_length=16)


def connection_error(exc: SubmissionError) -> HTTPException:
    return HTTPException(status_code=428 if exc.status == SubmissionStatus.INTERACTION_REQUIRED else 409, detail=exc.public_message)


@app.exception_handler(RequestValidationError)
async def validation_error(_request, _exc):
    # Validation errors must not echo passwords or other request inputs.
    return JSONResponse({"detail": "Invalid request."}, status_code=422)


@app.post("/connections", status_code=202)
async def create_connection(request: ConnectionCreate, _: Auth):
    try:
        attempt = await connections.start(request.owner_id, request.username.strip(), request.password, request.expected_code, request.job_id, remember_login=request.remember_login)
        return {"session": attempt.token, **attempt.public_status()}
    except SubmissionError as exc:
        raise connection_error(exc) from exc


@app.post("/connections/resume", status_code=202)
async def resume_connection(request: ConnectionClaim, _: Auth):
    if request.owner_id != request.user_id:
        raise HTTPException(status_code=422, detail="Invalid account.")
    try:
        attempt = await connections.resume(request.owner_id, request.observer_code)
        return {"session": attempt.token, **attempt.public_status()}
    except SubmissionError as exc:
        raise connection_error(exc) from exc


@app.get("/connections/{token}")
async def connection_status(token: str, owner_id: UUID, _: Auth):
    try:
        attempt = await connections.restore(token, owner_id)
        if attempt.state == "connected":
            session = browser_sessions.get(token, owner_id)
            async with session.lock:
                await browser_sessions.persist(session, attempt.profile)
        return {**attempt.public_status(), "profile": attempt.profile if attempt.state == "connected" else None}
    except SubmissionError as exc:
        raise connection_error(exc) from exc


@app.post("/connections/{token}/claim")
async def claim_connection(token: str, request: ConnectionClaim, _: Auth):
    try:
        await connections.claim(token, request.owner_id, request.user_id, request.observer_code)
        return {"ok": True}
    except SubmissionError as exc:
        raise connection_error(exc) from exc


@app.post("/connections/{token}/prepare", status_code=202)
async def prepare_connection(token: str, request: ConnectionPrepare, _: Auth):
    try:
        attempt = await connections.prepare(token, request.owner_id, request.job_id)
        return attempt.public_status()
    except SubmissionError as exc:
        raise connection_error(exc) from exc


@app.delete("/connections/{token}", status_code=204)
async def delete_connection(token: str, owner_id: UUID, _: Auth):
    await connections.delete(token, owner_id)
    from .credentials import delete
    delete(owner_id)


@app.delete("/connections/accounts/{owner_id}", status_code=204)
async def forget_account_connection(owner_id: UUID, _: Auth):
    from . import credentials, session_storage
    for attempt in list(connections.attempts.values()):
        if attempt.owner_id == owner_id:
            await connections.delete(attempt.token, owner_id)
    for path in session_storage.root().glob("*.json"):
        session_storage.delete(path.stem, str(owner_id))
    credentials.delete(owner_id)


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "exoplanet-world-submission", "status": "ok"}


@app.get("/status/{job_id}", response_model=SubmissionProgress)
def status(job_id: UUID, _: Auth) -> SubmissionProgress:
    current = submission_progress.get(job_id)
    if not current:
        raise HTTPException(status_code=404, detail="Submission progress is not available")
    return SubmissionProgress(percent=current.percent, message=current.message, active=current.active)


@app.post("/submit", response_model=SubmissionResponse)
async def submit(request: SubmissionRequest, _: Auth) -> SubmissionResponse:
    try:
        await asyncio.wait_for(submission_lock.acquire(), timeout=1.0)
    except TimeoutError as exc:
        raise HTTPException(status_code=429, detail="Another submission is in progress") from exc

    try:
        set_progress(request.job_id, 2, "Starting submission")
        async with asyncio.timeout(150):
            progress = lambda percent, message: set_progress(request.job_id, percent, message)
            work_root = Path(os.environ.get("EXORELAY_WORK_ROOT", "/work"))
            if request.browser_session:
                session, _ = await browser_sessions.restore(request.browser_session, request.owner_id)
                async with session.lock:
                    progress(12, "Checking connected AAVSO session")
                    profile = await browser_sessions.submission_profile(session, progress=progress)
                    if profile["observerCode"] != request.observer_code:
                        raise SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, "This AAVSO session belongs to a different observer code.")
                    progress(25, "Preparing observing site and equipment")
                    setup = await ensure_observing_setup(session.page, setup_for_job(work_root, request.job_id))
                    request.site_id = setup["siteId"]
                    request.equipment_id = setup["equipmentId"]
                    request.equipment_name = setup["equipmentName"]
                    report = artifact_path(work_root, str(request.job_id), request.report_path, max_bytes=MAX_REPORT_BYTES)
                    images = [artifact_path(work_root, str(request.job_id), relative, max_bytes=MAX_IMAGE_BYTES) for relative in request.image_paths]
                    if report.stat().st_size + sum(image.stat().st_size for image in images) > MAX_TOTAL_BYTES:
                        raise SubmissionError(SubmissionStatus.REJECTED, "The submission package is too large.")
                    result = await submit_form(session.page, request, report, images, progress)
                    try:
                        await browser_sessions.persist(session, profile)
                    except OSError:
                        pass  # A local cache failure must not discard a confirmed AAVSO receipt.
            else:
                result = await submit_to_aavso(request, work_root, progress)
            set_progress(request.job_id, 100, result.message, active=False)
            return result
    except SubmissionError as exc:
        set_progress(request.job_id, 100, exc.public_message, active=False)
        return SubmissionResponse(status=exc.status, message=exc.public_message)
    except TimeoutError:
        message = "AAVSO did not confirm whether the submission completed."
        set_progress(request.job_id, 100, message, active=False)
        return SubmissionResponse(
            status=SubmissionStatus.UNCERTAIN,
            message=message,
        )
    except PlaywrightError:
        message = "The AAVSO browser session ended without a receipt."
        set_progress(request.job_id, 100, message, active=False)
        return SubmissionResponse(
            status=SubmissionStatus.UNCERTAIN,
            message=message,
        )
    finally:
        submission_lock.release()
