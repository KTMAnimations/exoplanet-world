from __future__ import annotations

import asyncio
import os
import secrets
import time
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException
from playwright.async_api import Error as PlaywrightError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .automation import SubmissionError, submit_to_aavso
from .models import SubmissionProgress, SubmissionRequest, SubmissionResponse, SubmissionStatus

app = FastAPI(
    title="ExoRelay AAVSO Submitter",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["submission", "localhost", "127.0.0.1"],
)

submission_lock = asyncio.Semaphore(1)
submission_progress: dict[str, tuple[float, SubmissionProgress]] = {}


def set_progress(job_id: UUID, percent: int, message: str, *, active: bool = True) -> None:
    now = time.monotonic()
    submission_progress[str(job_id)] = (
        now,
        SubmissionProgress(percent=percent, message=message, active=active),
    )
    expired = [key for key, (updated, _) in submission_progress.items() if now - updated > 3600]
    for key in expired:
        submission_progress.pop(key, None)


def authorize(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = os.environ.get("EXORELAY_SUBMISSION_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Submission authentication is not configured")
    supplied = authorization.removeprefix("Bearer ") if authorization else ""
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Submission authentication failed")


Auth = Annotated[None, Depends(authorize)]


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "exorelay-submission", "status": "ok"}


@app.get("/status/{job_id}", response_model=SubmissionProgress)
def status(job_id: UUID, _: Auth) -> SubmissionProgress:
    current = submission_progress.get(str(job_id))
    if not current:
        raise HTTPException(status_code=404, detail="Submission progress is not available")
    return current[1]


@app.post("/submit", response_model=SubmissionResponse)
async def submit(request: SubmissionRequest, _: Auth) -> SubmissionResponse:
    try:
        await asyncio.wait_for(submission_lock.acquire(), timeout=1.0)
    except TimeoutError as exc:
        raise HTTPException(status_code=429, detail="Another submission is in progress") from exc

    try:
        set_progress(request.job_id, 2, "Starting submission")
        async with asyncio.timeout(150):
            result = await submit_to_aavso(
                request,
                Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")),
                lambda percent, message: set_progress(request.job_id, percent, message),
            )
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
