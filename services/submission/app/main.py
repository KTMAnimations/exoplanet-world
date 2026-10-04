from __future__ import annotations

import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from playwright.async_api import Error as PlaywrightError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .automation import SubmissionError, artifact_path, submit_form, submit_to_aavso, MAX_REPORT_BYTES, MAX_IMAGE_BYTES, MAX_TOTAL_BYTES
from .browser import BrowserSessions
from .setup import ensure_observing_setup, setup_for_job
from .models import SubmissionProgress, SubmissionRequest, SubmissionResponse, SubmissionStatus
from .progress import ProgressStore

browser_sessions = BrowserSessions()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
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


class BrowserCreate(BaseModel):
    owner_id: UUID
    expected_code: str | None = Field(default=None, max_length=16)
    viewport_width: int = Field(default=1280, ge=360, le=1280)


class BrowserAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner_id: UUID
    type: str = Field(pattern=r"^(click|text|key|scroll|reload|settings)$")
    x: float = Field(default=0, ge=0, le=1280)
    y: float = Field(default=0, ge=0, le=800)
    text: str = Field(default="", max_length=4096)
    key: str = Field(default="", pattern=r"^(|Tab|Shift\+Tab|Enter|Backspace|Delete|Escape|ArrowLeft|ArrowRight|ArrowUp|ArrowDown|Home|End|PageUp|PageDown|Control\+[acvx]|Control\+ArrowLeft|Control\+ArrowRight)$")
    delta_x: float = Field(default=0, ge=-2000, le=2000)
    delta_y: float = Field(default=0, ge=-2000, le=2000)


class BrowserFinish(BaseModel):
    owner_id: UUID
    job_id: UUID | None = None


def browser_error(exc: SubmissionError) -> HTTPException:
    return HTTPException(status_code=428 if exc.status == SubmissionStatus.INTERACTION_REQUIRED else 409, detail=exc.public_message)


@app.post("/browser", status_code=201)
async def create_browser(request: BrowserCreate, _: Auth):
    try:
        session = await browser_sessions.create(request.owner_id, request.expected_code, viewport_width=request.viewport_width)
        return {"session": session.token}
    except SubmissionError as exc:
        raise browser_error(exc) from exc


@app.get("/browser/{token}")
async def browser_snapshot(token: str, owner_id: UUID, _: Auth):
    try:
        return await browser_sessions.snapshot(browser_sessions.get(token, owner_id))
    except SubmissionError as exc:
        raise browser_error(exc) from exc
    except PlaywrightError as exc:
        raise HTTPException(status_code=502, detail="AAVSO is loading. Try refreshing the connected browser.") from exc


@app.post("/browser/{token}/action", status_code=204)
async def browser_action(token: str, request: BrowserAction, _: Auth):
    try:
        await browser_sessions.action(browser_sessions.get(token, request.owner_id), request.model_dump())
    except SubmissionError as exc:
        raise browser_error(exc) from exc


@app.post("/browser/{token}/finish")
async def finish_browser(token: str, request: BrowserFinish, _: Auth):
    try:
        session = browser_sessions.get(token, request.owner_id)
        async with session.lock, asyncio.timeout(135):
            profile = await browser_sessions.profile(session, include_equipment=request.job_id is None)
            setup = None
            if request.job_id:
                setup = await ensure_observing_setup(session.page, setup_for_job(Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")), request.job_id))
                profile["equipment"] = [{"id": setup["equipmentId"], "name": setup["equipmentName"], "site_id": setup["siteId"]}]
            return {**profile, "setup": setup}
    except SubmissionError as exc:
        raise browser_error(exc) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="AAVSO setup took too long. Retry; any saved site or equipment will be reused.") from exc
    except PlaywrightError as exc:
        raise HTTPException(status_code=502, detail="AAVSO's setup page did not finish loading. Retry in the connected browser.") from exc


@app.delete("/browser/{token}", status_code=204)
async def delete_browser(token: str, owner_id: UUID, _: Auth):
    await browser_sessions.delete(token, owner_id)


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
                session = browser_sessions.get(request.browser_session, request.owner_id)
                async with session.lock:
                    progress(12, "Checking connected AAVSO session")
                    profile = await browser_sessions.profile(session, include_equipment=False)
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
