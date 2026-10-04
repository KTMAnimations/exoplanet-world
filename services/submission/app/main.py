from __future__ import annotations

import asyncio
import os
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from playwright.async_api import Error as PlaywrightError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .automation import SubmissionError, submit_to_aavso
from .models import SubmissionRequest, SubmissionResponse, SubmissionStatus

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


@app.post("/submit", response_model=SubmissionResponse)
async def submit(request: SubmissionRequest, _: Auth) -> SubmissionResponse:
    try:
        await asyncio.wait_for(submission_lock.acquire(), timeout=1.0)
    except TimeoutError as exc:
        raise HTTPException(status_code=429, detail="Another submission is in progress") from exc

    try:
        async with asyncio.timeout(150):
            return await submit_to_aavso(
                request,
                Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")),
            )
    except SubmissionError as exc:
        return SubmissionResponse(status=exc.status, message=exc.public_message)
    except TimeoutError:
        return SubmissionResponse(
            status=SubmissionStatus.UNCERTAIN,
            message="AAVSO did not confirm whether the submission completed.",
        )
    except PlaywrightError:
        return SubmissionResponse(
            status=SubmissionStatus.UNCERTAIN,
            message="The AAVSO browser session ended without a receipt.",
        )
    finally:
        submission_lock.release()
