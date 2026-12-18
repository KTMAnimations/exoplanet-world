from __future__ import annotations

import asyncio
import json
import os
import logging
import math
import re
import secrets
import shutil
import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from playwright.async_api import Error as PlaywrightError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .automation import SubmissionError, submission_package, submit_form
from .browser import BrowserSessions
from .connections import AavsoConnections
from .setup import ensure_observing_setup, restore_matches, saved_matches, setup_for_job
from .models import SubmissionProgress, SubmissionRequest, SubmissionResponse, SubmissionStatus
from .outcomes import save_outcome
from .portal_queue import PortalTurn, portal_idle
from .progress import ProgressStore
from .timing import measure, stage
from .verification import VerificationGate, VerificationAction
from .receipts import SearchUnavailable, downloaded_match, find_matching_record

browser_sessions = BrowserSessions()
connections = AavsoConnections(browser_sessions, Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work"))))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    for task in list(submission_tasks.values()):
        task.cancel()
    await asyncio.gather(*submission_tasks.values(), return_exceptions=True)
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
STATUS_SAVE_INTERVAL = 30
submission_progress = ProgressStore()
submission_tasks: dict[str, asyncio.Task] = {}
submission_requests: dict[str, SubmissionRequest] = {}
submission_cancellations: set[tuple[str, UUID]] = set()
submission_start_lock = asyncio.Lock()
# The last step each attempt reached, for diagnosing its outcome.
submission_stages: dict[str, str] = {}
# Page loads before any upload are safe to repeat.
PAGE_ATTEMPTS = 3
PAGE_RETRY_SECONDS = 2
# AAVSO can list a new record after its receipt page. Search again before
# reporting an unconfirmed upload; the upload itself is never repeated.
CONFIRM_DELAYS = (0, 20, 40, 60)
EARLY_RECEIPT_SECONDS = 4
UPLOAD_ACKNOWLEDGED = "AAVSO acknowledged the upload"
RECORD = re.compile(r"https://apps\.aavso\.org/exosite/[gd]/([1-9]\d*)/?")


def set_progress(job_id: UUID, percent: int, message: str, *, active: bool = True) -> None:
    submission_progress.set(job_id, percent, message, active=active)


def authorize(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = os.environ.get("EXOPLANET_WORLD_SUBMISSION_TOKEN", os.environ.get("EXORELAY_SUBMISSION_TOKEN", ""))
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
    create_account: bool = False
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
        attempt = await connections.start(request.owner_id, request.username.strip(), request.password, request.expected_code, request.job_id, remember_login=request.remember_login, create_account=request.create_account)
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
async def connection_status(token: str, owner_id: UUID, _: Auth, preload: bool = False):
    try:
        session = browser_sessions.sessions.get(token)
        if session and session.owner_id == owner_id and session.verification and session.verification.active:
            account = session.verification.account
            return {"state": "verification", "connected": False, "percent": 65, "account": account,
                    "message": "Finish your AAVSO account below" if account else "Complete AAVSO verification below", "profile": None}
        attempt = await connections.restore(token, owner_id)
        if attempt.state == "connected":
            session = browser_sessions.get(token, owner_id)
            # Polling only extends the idle expiry. Login, claim and cookie
            # changes still save immediately, independent of this interval.
            due = session.persisted_at is None or time.monotonic() - session.persisted_at >= STATUS_SAVE_INTERVAL
            if not preload and due and not session.lock.locked():
                async with session.lock:
                    await browser_sessions.persist(session, attempt.profile)
        return {**attempt.public_status(), "profile": attempt.profile if attempt.state == "connected" else None}
    except SubmissionError as exc:
        raise connection_error(exc) from exc


def verification_for(token: str, owner_id: UUID):
    session = browser_sessions.get(token, owner_id)
    if not session.verification:
        raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "There is no active AAVSO verification screen.")
    session.verification.require_active()
    return session.verification


@app.get("/connections/{token}/verification")
async def verification_frame(token: str, owner_id: UUID, _: Auth):
    try:
        frame = await verification_for(token, owner_id).screenshot()
        return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff"})
    except SubmissionError as exc:
        raise connection_error(exc) from exc


@app.post("/connections/{token}/verification")
async def verification_action(token: str, owner_id: UUID, command: VerificationAction, _: Auth):
    try:
        return await verification_for(token, owner_id).act(command)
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
    from . import setup_hints
    setup_hints.delete(owner_id)


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "exoplanet-world-submission", "status": "ok"}


@app.get("/status/{job_id}", response_model=SubmissionProgress)
async def read_status(job_id: UUID, auth: Auth, after: int | None = None) -> SubmissionProgress:
    # A repeat read can return a new stage, challenge or receipt between polls.
    # Leave room for the round trip within the dashboard's 1.2s interval.
    if after is not None:
        await submission_progress.wait_for_change(job_id, after, timeout=0.85)
    return status(job_id, auth)


def status(job_id: UUID, _: Auth) -> SubmissionProgress:
    current = submission_progress.get(job_id)
    if not current:
        raise HTTPException(status_code=404, detail="Submission progress is not available")
    return SubmissionProgress(revision=current.revision, completed=current.completed, percent=current.percent, message=current.message, active=current.active,
                              upload_acknowledged=UPLOAD_ACKNOWLEDGED in current.completed,
                              interaction_required=current.interaction_required, cancellable=current.cancellable,
                              attempt_id=current.attempt_id, result=current.result)


class SubmissionCancel(BaseModel):
    owner_id: UUID
    attempt_id: UUID


def accepted_report(report: Path, request: SubmissionRequest) -> Path:
    """The report as uploaded. A filter label Exosite cannot accept uses EXOTIC's custom form."""
    from .aavso_filters import compatible_report
    from .session_storage import root
    try:
        original = report.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return report  # Package validation reports an unreadable report.
    text = compatible_report(original)
    if text == original:
        return report
    directory = root().parent / "submission-reports" / str(request.attempt_id or request.job_id)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    copy = directory / report.name
    with open(copy, "w", encoding="utf-8", newline="", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
        file.write(text)
    return copy


def complete_submission(request: SubmissionRequest, result: SubmissionResponse) -> None:
    stage = submission_stages.pop(str(request.job_id), None)
    if result.status != SubmissionStatus.SUBMITTED:
        # Public messages and step names only; never credentials or page content.
        logging.getLogger(__name__).warning("AAVSO %s for job %s attempt %s ended %s after %r: %s",
            "check" if request.verify_only else "submission", request.job_id, request.attempt_id, result.status.value, stage, result.message)
    try:
        save_outcome(request.job_id, request.attempt_id, result)
    except OSError:
        logging.getLogger(__name__).error("Could not persist the AAVSO outcome for job %s", request.job_id)
    submission_progress.set(request.job_id, 100, result.message, active=False, attempt_id=request.attempt_id, result=result)


@app.post("/submissions/{job_id}/cancel", response_model=SubmissionProgress)
async def cancel_submission(job_id: UUID, request: SubmissionCancel, _: Auth):
    async with submission_start_lock:
        key = str(job_id)
        original = submission_requests.get(key)
        if original is None:
            raise HTTPException(status_code=404, detail="This submission attempt is no longer active. Check its status.")
        if original.owner_id != request.owner_id:
            raise HTTPException(status_code=403, detail="This submission belongs to another account.")
        current = submission_progress.get(job_id)
        if original.attempt_id != request.attempt_id or not current or current.attempt_id != request.attempt_id:
            raise HTTPException(status_code=409, detail="This submission attempt has changed. Check its status.")
        if not current.active:
            return status(job_id, None)
        if not current.cancellable:
            raise HTTPException(status_code=409, detail="The final AAVSO submit has started. Wait for its result.")
        task = submission_tasks.get(key)
        if task is None or task.done():
            raise HTTPException(status_code=409, detail="Check the latest submission status before retrying.")
        cancellation = (key, request.attempt_id)
        submission_cancellations.add(cancellation)
        try:
            # The event loop cannot start the final click between this check and
            # cancel(): submit_form marks progress non-cancellable before awaiting it.
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if submission_progress.get(job_id).active:
                # A queued task can be cancelled before its coroutine ever starts.
                complete_submission(original, SubmissionResponse(status=SubmissionStatus.CANCELLED,
                    message="Submission cancelled. No report was submitted."))
        finally:
            submission_cancellations.discard(cancellation)
        return status(job_id, None)


class WithdrawalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    job_id: UUID
    owner_id: UUID
    browser_session: str = Field(pattern=r"^[a-zA-Z0-9_-]{40,100}$")
    observer_code: str = Field(min_length=1, max_length=16)
    record: int = Field(ge=1, le=9_999_999_999)
    report_path: str = Field(min_length=1, max_length=512)
    attempt_id: UUID | None = None

    @field_validator("report_path")
    @classmethod
    def validate_report_path(cls, value: str) -> str:
        return SubmissionRequest._safe_relative_path(value, {".txt"})


class WithdrawalResponse(BaseModel):
    # withdrawn: the record is gone. missing: it was already gone. Every other status deleted nothing
    # except unconfirmed, where the delete was requested and AAVSO's search could not be read afterwards.
    status: Literal["withdrawn", "missing", "mismatch", "busy", "reconnect", "failed", "unconfirmed"]
    message: str


@asynccontextmanager
async def portal_session(request: SubmissionRequest | WithdrawalRequest):
    # Browser startup can itself wait for another session to close. Reserve
    # this session before rejoining the queue, including on cancellation.
    async with AsyncExitStack() as stack:
        async with portal_idle(), stage("session"):
            async with asyncio.timeout(30):
                session, _ = await browser_sessions.restore(request.browser_session, request.owner_id)
            await stack.enter_async_context(session.lock)
        yield session


@app.post("/withdrawals", response_model=WithdrawalResponse)
async def withdraw_submission(request: WithdrawalRequest, _: Auth) -> WithdrawalResponse:
    """Delete this observation's record from AAVSO for its observer, after the person confirmed it."""
    from .automation import artifact_path, delete_record, MAX_REPORT_BYTES
    requested = False
    turn = PortalTurn(submission_lock, request.owner_id, request.observer_code)
    record_url = f"https://apps.aavso.org/exosite/g/{request.record}"
    try:
        try:
            async with asyncio.timeout(20):
                await turn.acquire()
        except TimeoutError:
            return WithdrawalResponse(status="busy", message="Another AAVSO submission is running. Nothing was deleted; try again shortly.")
        async with asyncio.timeout(150):
            work_root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work")))
            report = accepted_report(artifact_path(work_root, str(request.job_id), request.report_path, max_bytes=MAX_REPORT_BYTES), request)
            async with portal_session(request) as session:
                found = await find_matching_record(session.page, report, request.observer_code)
                if not found:
                    return WithdrawalResponse(status="missing", message="AAVSO has no record of this report. Nothing was deleted.")
                if not await downloaded_match(session.page, str(request.record), report.read_bytes(), None):
                    return WithdrawalResponse(status="mismatch", message="AAVSO lists this report under a different record. Nothing was deleted; check your AAVSO records.")
                profile = await browser_sessions.submission_profile(session)
                if profile["observerCode"] != request.observer_code:
                    return WithdrawalResponse(status="reconnect", message="This AAVSO session belongs to a different observer code. Nothing was deleted.")
                from .credentials import load as load_credentials
                saved_login = load_credentials(session.owner_id)
                if saved_login and saved_login.get("observer_code") != request.observer_code:
                    saved_login = None
                requested = True
                await delete_record(session.page, request.record, credentials=saved_login,
                                    renew_login=lambda: browser_sessions.renew_exosite_login(session, saved_login))
                for wait in (0, 3, 6):
                    if wait:
                        async with portal_idle():
                            await asyncio.sleep(wait)
                    # A second upload of the same report under another number is a different record.
                    if await find_matching_record(session.page, report, request.observer_code) != record_url:
                        logging.getLogger(__name__).warning("AAVSO record %s withdrawn for job %s", request.record, request.job_id)
                        return WithdrawalResponse(status="withdrawn", message="Removed from AAVSO. Your reduction and downloads are still saved.")
                return WithdrawalResponse(status="failed", message="AAVSO still lists this record. Delete it from your AAVSO records.")
    except SubmissionError as exc:
        if requested:
            return WithdrawalResponse(status="unconfirmed", message="AAVSO was asked to delete the record but its search could not be read. Check again shortly.")
        reconnect = exc.status in {SubmissionStatus.INTERACTION_REQUIRED, SubmissionStatus.INVALID_CREDENTIALS}
        return WithdrawalResponse(status="reconnect" if reconnect else "failed", message=f"{exc.public_message} Nothing was deleted.")
    except (TimeoutError, PlaywrightError):
        return WithdrawalResponse(status="unconfirmed" if requested else "failed",
            message="AAVSO was asked to delete the record but did not confirm it. Check again shortly." if requested
                    else "AAVSO did not respond. Nothing was deleted; try again.")
    finally:
        turn.close()
        from .session_storage import root
        shutil.rmtree(root().parent / "submission-reports" / str(request.job_id), ignore_errors=True)


@app.post("/submissions", status_code=202)
async def start_submission(request: SubmissionRequest, _: Auth):
    async with submission_start_lock:
        return await enqueue_submission(request)


async def enqueue_submission(request: SubmissionRequest):
    if not request.attempt_id:
        raise HTTPException(status_code=422, detail="An attempt ID is required.")
    key = str(request.job_id)
    previous = submission_progress.get(request.job_id)
    if previous and previous.attempt_id == request.attempt_id:
        return {"accepted": True}
    if key in submission_tasks and not submission_tasks[key].done():
        raise HTTPException(status_code=409, detail="This observation is already being checked or submitted.")
    # Record the attempt before browser startup. submit() validates the package
    # and owned session inside the cancellable task before any AAVSO operation.
    submission_progress.set(request.job_id, 1, "Checking AAVSO" if request.verify_only else "Starting submission", attempt_id=request.attempt_id, cancellable=True)
    async def run():
        try:
            result = await submit(request)
        except asyncio.CancelledError:
            cancelled = (key, request.attempt_id) in submission_cancellations
            result = SubmissionResponse(status=SubmissionStatus.CANCELLED if cancelled else SubmissionStatus.UNCERTAIN,
                message="Submission cancelled. No report was submitted." if cancelled else "The AAVSO connection ended. Check AAVSO before retrying.")
        except BaseException:
            result = SubmissionResponse(status=SubmissionStatus.UNCERTAIN, message="The AAVSO connection ended. Check AAVSO before retrying.")
        complete_submission(request, result)
    submission_requests[key] = request
    submission_tasks[key] = asyncio.create_task(run())
    # Bound completed task bookkeeping without removing active tasks.
    for old_key, task in list(submission_tasks.items()):
        if old_key != key and task.done():
            submission_tasks.pop(old_key, None)
            submission_requests.pop(old_key, None)
    return {"accepted": True}


@stage("receipt_check")
async def confirm_upload(page, report: Path, observer_code: str, linked: str | None, progress,
                         checked: set[str], *, acknowledged: bool) -> str | None:
    """Return the verified record for an upload that was sent. Never sends it again."""
    record = RECORD.fullmatch(linked or "")
    if record:
        # The receipt page's record must contain this exact report, as a search result would.
        progress(92, "Verifying the record AAVSO created")
        try:
            if await downloaded_match(page, record[1], report.read_bytes(), progress):
                return f"https://apps.aavso.org/exosite/g/{record[1]}"
            checked.add(record[1])
        except (SubmissionError, PlaywrightError):
            pass
    delays = list(CONFIRM_DELAYS)
    for check, delay in enumerate(delays, 1):
        if check > 1:
            if delay:
                async with portal_idle(), stage("receipt_wait"):
                    deadline = time.monotonic() + delay
                    while (remaining := deadline - time.monotonic()) > 0:
                        progress(92, f"AAVSO has not listed the new record yet. Checking again in {math.ceil(remaining)}s")
                        await asyncio.sleep(min(1, remaining))
                    progress(92, "Waiting to check the AAVSO receipt")
            progress(92, f"Checking AAVSO for the new record (check {check} of {len(delays)})")
        started = time.monotonic()
        try:
            receipt = await find_matching_record(page, report, observer_code, progress, checked)
        except SearchUnavailable:
            # A failed endpoint is different from a healthy but delayed listing.
            # Keep the sent attempt unconfirmed. A later check only reads AAVSO.
            raise
        except (SubmissionError, PlaywrightError):
            continue
        if receipt:
            return receipt
        # A fast, empty listing just after a positive acknowledgement may
        # lag the upload. Split the first pause without losing later checks.
        # Never add traffic after a failed/slow search or repeat old ZIPs.
        if (check == 1 and acknowledged and not linked and not checked
                and len(delays) > 1 and delays[1] > EARLY_RECEIPT_SECONDS
                and time.monotonic() - started < 2):
            delays[1:2] = [EARLY_RECEIPT_SECONDS, delays[1] - EARLY_RECEIPT_SECONDS]
    return None


async def submit(request: SubmissionRequest) -> SubmissionResponse:
    async with measure("check" if request.verify_only else "upload") as sample:
        result = await _submit(request)
        sample.outcome = result.status.value
        return result


async def _submit(request: SubmissionRequest) -> SubmissionResponse:
    upload_started = False
    acquired = False
    turn = PortalTurn(submission_lock, request.owner_id, request.observer_code)
    gate = None
    completed: list[str] = []
    current_percent = 2
    def progress(percent, message):
        nonlocal current_percent
        current_percent = max(current_percent, min(percent, 99))
        submission_stages[str(request.job_id)] = message
        submission_progress.set(request.job_id, current_percent, message, attempt_id=request.attempt_id, cancellable=not upload_started, completed=tuple(completed))
    def profile_progress(percent, message):
        # These helpers report a whole connection's progress. Account checks
        # occupy only 12–24% of the submission, including any renewed sign-in.
        progress(12 + round(12 * max(0, min(percent, 100)) / 100), message)
    def form_progress(percent, message):
        nonlocal upload_started
        upload_started = upload_started or percent == 88
        # A form receipt still needs the exact-report search before completion.
        progress(min(percent, 90), message)

    try:
        # The deadline includes initial admission and every re-entry.
        async with asyncio.timeout(1200):
            if turn.busy():
                progress(2, "Waiting for another AAVSO submission or check to finish")
            await turn.acquire()
            acquired = True
            progress(2, "Checking AAVSO" if request.verify_only else "Starting submission")
            work_root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work")))
            report, images = submission_package(request, work_root)
            report = accepted_report(report, request)
            completed.append(f"Checked the EXOTIC report and {len(images)} image" + ("" if len(images) == 1 else "s"))
            progress(3, "Opening your AAVSO session")
            async with portal_session(request) as session:
                def verification_changed(active):
                    submission_progress.set(request.job_id, current_percent, "Complete AAVSO verification below" if active else "Continuing AAVSO", interaction_required=active, attempt_id=request.attempt_id, cancellable=not upload_started, completed=tuple(completed))
                if session.verification:
                    session.verification.close()
                gate = session.verification = VerificationGate(session.page, verification_changed)

                completed.append("Opened the AAVSO session")
                session_steps = len(completed)

                async def attempt() -> SubmissionResponse:
                    del completed[session_steps:]  # A pre-upload retry checks these steps again.
                    checked: set[str] = set()
                    async with stage("duplicate_check"):
                        receipt = await find_matching_record(session.page, report, request.observer_code,
                                                             lambda _percent, message: progress(8, message), checked)
                    if receipt:
                        return SubmissionResponse(status=SubmissionStatus.SUBMITTED, message="Confirmed in AAVSO: the downloaded report matches this EXOTIC run.", receipt_url=receipt)
                    if request.verify_only:
                        return SubmissionResponse(status=SubmissionStatus.UNCERTAIN, message="No matching report found on AAVSO.")
                    completed.append("Checked AAVSO for a duplicate report")
                    observing_setup = setup_for_job(work_root, request.job_id)
                    if observing_setup.get("instrument") == "liverpool":
                        from .liverpool_setup import validate_report as validate_liverpool_report
                        metadata = json.loads((work_root / str(request.job_id) / "observing-setup.json").read_text())
                        validate_liverpool_report(metadata, report)
                    if observing_setup.get("instrument") == "lco":
                        from .lco_setup import validate_report
                        metadata = json.loads((work_root / str(request.job_id) / "observing-setup.json").read_text())
                        validate_report(metadata, report)
                    if observing_setup.get("instrument") in {"eso", "noirlab"}:
                        from importlib import import_module
                        validate_archive_report = import_module(f".{observing_setup['instrument']}_setup", __package__).validate_report
                        metadata = json.loads((work_root / str(request.job_id) / "observing-setup.json").read_text())
                        validate_archive_report(metadata, report)
                    from . import setup_hints
                    from .credentials import load as load_credentials
                    setup_key = json.dumps(observing_setup, sort_keys=True, default=str)
                    checked_steps = len(completed)
                    reused = False

                    async def prepared(reuse: bool) -> tuple[dict, dict]:
                        """The verified account and the AAVSO records for this setup. With `reuse`, a check
                        this browser made within REUSE_SECONDS stands and AAVSO is not asked again."""
                        nonlocal reused
                        recent = browser_sessions.recent_profile(session) if reuse else None
                        known = browser_sessions.recent_setup(session, setup_key) if reuse else None
                        reused = bool(recent or known)
                        if not recent:
                            progress(12, "Checking connected AAVSO session")
                        profile = recent or await browser_sessions.submission_profile(session, progress=profile_progress)
                        if profile["observerCode"] != request.observer_code:
                            raise SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, "This AAVSO session belongs to a different observer code.")
                        completed.append(f"Verified observer code {request.observer_code}")
                        if known:
                            setup, steps = known
                            completed.extend(steps)
                            return profile, setup
                        progress(25, "Loading saved observing sites from AAVSO")
                        hints = setup_hints.load(session.owner_id, request.observer_code)
                        restore_matches(session.page, hints)
                        verified = len(completed)
                        setup = await ensure_observing_setup(session.page, observing_setup, progress, completed.append)
                        browser_sessions.remember_setup(session, setup_key, (setup, tuple(completed[verified:])))
                        matches = saved_matches(session.page)
                        if matches != hints:
                            try:
                                setup_hints.save(session.owner_id, request.observer_code, matches)
                            except OSError:
                                pass  # The next sign-in reads the full list once more.
                        return profile, setup

                    async def send(profile: dict, setup: dict) -> SubmissionResponse:
                        request.site_id = setup["siteId"]
                        request.equipment_id = setup["equipmentId"]
                        request.equipment_name = setup["equipmentName"]
                        saved_login = load_credentials(session.owner_id)
                        if saved_login and saved_login.get("observer_code") != request.observer_code:
                            saved_login = None
                        return await submit_form(session.page, request, report, images, form_progress,
                                                 credentials=saved_login, on_complete=completed.append,
                                                 on_authenticated=lambda: browser_sessions.persist(session, profile),
                                                 renew_login=lambda: browser_sessions.renew_exosite_login(session, saved_login, progress=form_progress))

                    for reuse in (True, False):
                        del completed[checked_steps:]
                        try:
                            result = await send(*await prepared(reuse))
                            break
                        except SubmissionError as exc:
                            if upload_started:
                                result = SubmissionResponse(status=SubmissionStatus.UNCERTAIN, message=exc.public_message)
                                break
                            # Nothing was sent. When an earlier check was relied on and AAVSO no longer
                            # agrees with it, check the account and setup in full and send once.
                            if not reused or exc.status not in {SubmissionStatus.SETUP_MISMATCH, SubmissionStatus.INTERACTION_REQUIRED,
                                                                SubmissionStatus.INVALID_CREDENTIALS}:
                                raise
                            browser_sessions.forget_checks(session)
                    if result.status == SubmissionStatus.SUBMITTED:
                        completed.append(UPLOAD_ACKNOWLEDGED)
                        progress(92, "Confirming the AAVSO receipt")
                    if result.status in {SubmissionStatus.SUBMITTED, SubmissionStatus.UNCERTAIN}:
                        try:
                            receipt = await confirm_upload(session.page, report, request.observer_code, result.receipt_url,
                                                           progress, checked, acknowledged=result.status == SubmissionStatus.SUBMITTED)
                        except SearchUnavailable:
                            prefix = ("AAVSO acknowledged the upload." if result.status == SubmissionStatus.SUBMITTED
                                      else "The upload is unconfirmed.")
                            return SubmissionResponse(status=SubmissionStatus.UNCERTAIN, search_unavailable=True,
                                upload_acknowledged=result.status == SubmissionStatus.SUBMITTED,
                                message=f"{prefix} AAVSO search is unavailable. Check the receipt later. Do not upload again.")
                        if receipt:
                            result = SubmissionResponse(status=SubmissionStatus.SUBMITTED, message="Confirmed in AAVSO: the downloaded report matches this EXOTIC run.", receipt_url=receipt)
                        else:
                            # Uncertain until the exact report is found; this blocks a duplicate upload.
                            message = ("AAVSO accepted the upload, but its search has not listed the record yet. It will be confirmed "
                                       "automatically; do not upload it again.") if result.status == SubmissionStatus.SUBMITTED else (
                                       f"{result.message} AAVSO has not listed a matching report yet. Check AAVSO again before retrying.")
                            result = SubmissionResponse(status=SubmissionStatus.UNCERTAIN, message=message,
                                upload_acknowledged=result.status == SubmissionStatus.SUBMITTED)
                    return result

                for page_attempt in range(1, PAGE_ATTEMPTS + 1):
                    try:
                        result = await attempt()
                        break
                    except PlaywrightError:
                        if upload_started or page_attempt == PAGE_ATTEMPTS or session.page.is_closed():
                            raise
                        progress(current_percent, f"AAVSO's page did not finish loading. Retrying ({page_attempt + 1} of {PAGE_ATTEMPTS})")
                        async with portal_idle(), stage("retry_wait"):
                            await asyncio.sleep(PAGE_RETRY_SECONDS * page_attempt)
            set_progress(request.job_id, 100, result.message, active=False)
            return result
    except SubmissionError as exc:
        unavailable = isinstance(exc, SearchUnavailable)
        message = exc.public_message
        status = SubmissionStatus.UNCERTAIN if upload_started else exc.status
        if not upload_started and status == SubmissionStatus.UNCERTAIN and not request.verify_only:
            # Only the duplicate check ran. Nothing was sent, so this attempt can be retried.
            status = SubmissionStatus.REJECTED
            reason = "AAVSO search is unavailable." if unavailable else "The AAVSO duplicate check did not finish."
            message = f"{reason} No report was submitted. Try again shortly."
        set_progress(request.job_id, 100, message, active=False)
        return SubmissionResponse(status=status, message=message, search_unavailable=unavailable,
                                  upload_acknowledged=UPLOAD_ACKNOWLEDGED in completed)
    except TimeoutError:
        if not acquired:
            message = "Another AAVSO submission is still running. No upload was submitted; try again shortly."
            status = SubmissionStatus.REJECTED
        elif upload_started:
            message, status = "AAVSO did not confirm whether the submission completed.", SubmissionStatus.UNCERTAIN
        else:
            message, status = "AAVSO took too long to prepare the submission. No upload was submitted; try again.", SubmissionStatus.SETUP_MISMATCH
        set_progress(request.job_id, 100, message, active=False)
        return SubmissionResponse(status=status, message=message, upload_acknowledged=UPLOAD_ACKNOWLEDGED in completed)
    except PlaywrightError:
        message = "The AAVSO browser session ended without a receipt." if upload_started else "AAVSO's page did not finish loading. No upload was submitted; try again."
        set_progress(request.job_id, 100, message, active=False)
        return SubmissionResponse(
            status=SubmissionStatus.UNCERTAIN if upload_started else SubmissionStatus.SETUP_MISMATCH,
            message=message,
            upload_acknowledged=UPLOAD_ACKNOWLEDGED in completed,
        )
    finally:
        turn.close()
        if gate:
            gate.close()
        from .session_storage import root
        shutil.rmtree(root().parent / "submission-reports" / str(request.attempt_id or request.job_id), ignore_errors=True)
