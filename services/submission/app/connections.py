from __future__ import annotations

import asyncio
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from playwright.async_api import Error as PlaywrightError
from pydantic import SecretStr

from .automation import SubmissionError, authenticate
from .browser import BrowserSessions, MAX_SECONDS, saved_identity
from .models import SubmissionStatus
from .timing import measure
from .verification import VerificationGate
from . import credentials


@dataclass
class ConnectionAttempt:
    token: str
    owner_id: UUID
    created_at: float = field(default_factory=time.monotonic)
    state: str = "connecting"
    percent: int = 5
    message: str = "Connecting to AAVSO"
    error_code: str | None = None
    remember_login: bool = False
    profile: dict | None = None
    task: asyncio.Task | None = field(default=None, repr=False)

    def public_status(self) -> dict:
        return {"state": self.state, "percent": self.percent, "message": self.message,
                "errorCode": self.error_code, "connected": self.state == "connected"}


class AavsoConnections:
    def __init__(self, browsers: BrowserSessions, work_root: Path):
        self.browsers = browsers
        self.work_root = work_root
        self.attempts: dict[str, ConnectionAttempt] = {}
        self.login_times: dict[UUID, deque] = defaultdict(deque)
        self.lock = asyncio.Lock()
        self.resume_lock = asyncio.Lock()

    def get(self, token: str, owner_id: UUID) -> ConnectionAttempt:
        attempt = self.attempts.get(token)
        if attempt is None or attempt.owner_id != owner_id:
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Sign in to AAVSO again.")
        if time.monotonic() - attempt.created_at > MAX_SECONDS:
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Your AAVSO session expired. Sign in again.")
        if attempt.state == "connected":
            self.browsers.get(token, owner_id)
        return attempt

    async def restore(self, token: str, owner_id: UUID) -> ConnectionAttempt:
        if token in self.attempts:
            return self.get(token, owner_id)
        session, profile = await self.browsers.restore(token, owner_id)
        if token in self.attempts:
            return self.get(token, owner_id)
        attempt = ConnectionAttempt(token, owner_id, created_at=session.created_at,
            state="connected", percent=100, message="AAVSO connected", profile=profile)
        self.attempts[token] = attempt
        return attempt

    async def resume(self, owner_id: UUID, expected_code: str) -> ConnectionAttempt:
        async with self.resume_lock:
            return await self._resume(owner_id, expected_code)

    async def _resume(self, owner_id: UUID, expected_code: str) -> ConnectionAttempt:
        for attempt in list(self.attempts.values()):
            if attempt.owner_id == owner_id:
                if attempt.state in {"connecting", "verification", "failed"}:
                    return attempt
                try:
                    self.get(attempt.token, owner_id)
                    return attempt
                except SubmissionError:
                    pass
        saved = credentials.load(owner_id)
        if not saved or saved["observer_code"] != expected_code:
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Sign in to AAVSO to save your login for automatic reconnection.")
        return await self.start(owner_id, saved["username"], SecretStr(saved["password"]), expected_code, None,
                                remember_login=True, saved_device=True)

    async def start(self, owner_id: UUID, username: str, password: SecretStr,
                    expected_code: str | None, job_id: UUID | None, *, remember_login: bool = False,
                    saved_device: bool = False, create_account: bool = False) -> ConnectionAttempt:
        async with self.lock:
            now = time.monotonic()
            recent = self.login_times[owner_id]
            while recent and now - recent[0] >= 900:
                recent.popleft()
            if len(recent) >= 5:
                raise SubmissionError(SubmissionStatus.REJECTED, "Too many sign-in attempts. Wait 15 minutes before trying again.")
            for attempt in list(self.attempts.values()):
                if attempt.owner_id == owner_id:
                    await self.delete(attempt.token, owner_id)
                elif attempt.state not in {"connecting", "verification"} and (now - attempt.created_at > MAX_SECONDS or attempt.token not in self.browsers.sessions):
                    self.attempts.pop(attempt.token, None)
            if len(self.attempts) >= 8:
                raise SubmissionError(SubmissionStatus.REJECTED, "AAVSO connections are busy. Try again shortly.")
            recent.append(now)
            attempt = ConnectionAttempt(secrets.token_urlsafe(48), owner_id, remember_login=remember_login)
            self.attempts[attempt.token] = attempt
            attempt.task = asyncio.create_task(self._connect(attempt, username, password, expected_code, remember_login, saved_device, create_account))
            return attempt

    async def claim(self, token: str, owner_id: UUID, user_id: UUID, observer_code: str) -> None:
        """Bind a verified login to its canonical application account."""
        async with self.lock:
            attempt = self.get(token, owner_id)
            if attempt.state != "connected" or not attempt.profile or attempt.profile.get("observerCode") != observer_code:
                raise SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, "AAVSO account verification is required.")
            session = self.browsers.get(token, owner_id)
            async with session.lock:
                if session.observer_code != observer_code:
                    raise SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, "AAVSO observer code does not match.")
                if attempt.remember_login:
                    credentials.claim(owner_id, user_id)
                else:
                    credentials.delete(user_id)
                attempt.owner_id = user_id
                session.owner_id = user_id
                session.expected_code = observer_code
                await self.browsers.persist(session, attempt.profile)

    async def prepare(self, token: str, owner_id: UUID, job_id: UUID | None) -> ConnectionAttempt:
        await self.restore(token, owner_id)
        async with self.lock:
            attempt = self.get(token, owner_id)
            if attempt.state in {"connecting", "verification"}:
                raise SubmissionError(SubmissionStatus.REJECTED, "AAVSO connection is already in progress.")
            session = self.browsers.get(token, owner_id)
            if session.lock.locked():
                raise SubmissionError(SubmissionStatus.REJECTED, "An AAVSO operation is already in progress. Finish its verification first.")
            if not session.observer_code:
                raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Sign in to AAVSO again.")
            attempt.state, attempt.percent, attempt.message = "connecting", 65, "Checking your AAVSO account"
            attempt.error_code = None
            attempt.task = asyncio.create_task(self._prepare(attempt))
            return attempt

    def _progress(self, attempt: ConnectionAttempt, percent: int, message: str) -> None:
        attempt.percent = max(attempt.percent, percent)
        attempt.message = message

    def _verification(self, attempt, session):
        def change(active):
            attempt.state = "verification" if active else "connecting"
            attempt.message = ("Finish your AAVSO account below" if gate.account else "Complete AAVSO verification below") if active else "Continuing your AAVSO connection"
        if session.verification:
            session.verification.close()
        gate = session.verification = VerificationGate(session.page, change)

    async def _connect(self, attempt: ConnectionAttempt, username: str, password: SecretStr,
                       expected_code: str | None, remember_login: bool = False,
                       saved_device: bool = False, create_account: bool = False) -> None:
        flow = "registration" if create_account else "reconnect" if saved_device else "login"
        try:
            async with measure(flow), asyncio.timeout(1200):
                # Renewing a remembered login starts from AAVSO's saved cookies,
                # so AAVSO sees a known browser instead of asking for a new
                # code. A typed password always signs in from a clean browser.
                device = credentials.load_device(attempt.owner_id, username) if saved_device else None
                session = await self.browsers.create(attempt.owner_id, expected_code, token=attempt.token, navigate=False,
                                                     storage_state=device)
                if saved_device and expected_code:
                    # The live token check still runs. Only when its digest matches is the observer-code
                    # lookup, and AAVSO's ten-second pause before it, skipped.
                    session.observer_identity = saved_identity(
                        {"observer_identity": credentials.load_identity(attempt.owner_id, username), "observer_code": expected_code},
                        credentials.DEVICE_SECONDS)
                self._verification(attempt, session)
                async with session.lock:
                    await authenticate(session.page, username, password.get_secret_value(),
                                       lambda percent, message: self._progress(attempt, percent, message),
                                       **({"create_account": True} if create_account else {}))
                await self._load_profile(attempt, after_login=True)
                if remember_login:
                    credentials.save(attempt.owner_id, username, password.get_secret_value(), session.observer_code)
                else:
                    credentials.delete(attempt.owner_id)
                password = None
                username = ""
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._failed(attempt, exc)

    async def _prepare(self, attempt: ConnectionAttempt) -> None:
        try:
            async with measure("prepare"), asyncio.timeout(1200):
                await self._load_profile(attempt)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._failed(attempt, exc)

    async def _load_profile(self, attempt: ConnectionAttempt, *, after_login: bool = False) -> None:
        session = self.browsers.get(attempt.token, attempt.owner_id)
        self._verification(attempt, session)
        async with session.lock:
            # Submission verifies the final observation's site and equipment
            # directly in the portal. The inventory costs an extra API slot.
            profile = await self.browsers.profile(session, include_equipment=False, after_login=after_login,
                                                 progress=lambda percent, message: self._progress(attempt, percent, message))
            attempt.profile = {**profile, "setup": None}
            await self.browsers.persist(session, attempt.profile)
            attempt.state, attempt.percent, attempt.message = "connected", 100, "AAVSO connected"

    async def _failed(self, attempt: ConnectionAttempt, exc: Exception) -> None:
        if isinstance(exc, SubmissionError):
            attempt.error_code = exc.status.value
            attempt.message = exc.public_message
        elif isinstance(exc, TimeoutError):
            attempt.error_code, attempt.message = "timeout", "AAVSO took too long to respond. Try again; saved setup entries will be reused."
        elif isinstance(exc, PlaywrightError):
            attempt.error_code, attempt.message = "unavailable", "AAVSO did not finish loading. Try again."
        else:
            attempt.error_code, attempt.message = "unavailable", "Could not connect to AAVSO. Try again."
        attempt.state = "failed"
        attempt.profile = None
        try:
            await self.browsers.delete(attempt.token, attempt.owner_id)
        except PlaywrightError:
            pass

    async def delete(self, token: str, owner_id: UUID) -> None:
        attempt = self.attempts.get(token)
        if attempt and attempt.owner_id == owner_id:
            if attempt.task and not attempt.task.done():
                attempt.task.cancel()
                await asyncio.gather(attempt.task, return_exceptions=True)
            self.attempts.pop(token, None)
        await self.browsers.delete(token, owner_id)

    async def close(self) -> None:
        # Graceful deployment closes Chromium, but preserves verified cookie state.
        for attempt in list(self.attempts.values()):
            if attempt.task and not attempt.task.done():
                attempt.task.cancel()
                await asyncio.gather(attempt.task, return_exceptions=True)
