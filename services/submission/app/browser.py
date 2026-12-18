from __future__ import annotations

import asyncio
import hashlib
import math
import re
import secrets
import time
from dataclasses import dataclass, field
from uuid import UUID

from playwright.async_api import BrowserContext, Page, TimeoutError as PlaywrightTimeoutError, async_playwright

from .automation import goto_aavso, ProgressReporter, SubmissionError, launch_browser, report_progress, require_aavso_navigation, restrict_browser_network, authenticate, finish_exosite_sign_in, AAVSO_EXOSITE_LOGIN_URL, AAVSO_SUBMIT_URL, AAVSO_SETTINGS_URL, account_settings_ready
from .models import SubmissionStatus
from .portal_queue import portal_idle
from .timing import stage
from . import session_storage
from .verification import VerificationGate, verify_if_needed

VIEWPORT = {"width": 1280, "height": 800}
IDLE_SECONDS = 4 * 60 * 60
MAX_SECONDS = 12 * 60 * 60
# The live token check runs before every action; the observer-code lookup it
# gates is reused for the session's life, also after the service restarts.
OBSERVER_CACHE_SECONDS = MAX_SECONDS
# A queue of submissions checks the account and each observing setup once. A check
# made in this browser stands for this long; whatever AAVSO then refuses before an
# upload is checked again in full.
REUSE_SECONDS = 15 * 60


@dataclass(frozen=True)
class VerifiedObserver:
    token_digest: bytes = field(repr=False)
    checked_at: float
    code: str
    payload: object
    max_age: float = OBSERVER_CACHE_SECONDS


@dataclass
class RecentChecks:
    """What one signed-in browser last verified at AAVSO, with monotonic times."""
    account: tuple[float, dict] | None = None
    setups: dict[str, tuple[float, object]] = field(default_factory=dict)


@dataclass
class ConnectedBrowser:
    token: str
    owner_id: UUID
    context: BrowserContext
    page: Page
    expected_code: str | None
    created_at: float = field(default_factory=time.monotonic)
    touched_at: float = field(default_factory=time.monotonic)
    observer_code: str | None = None
    verification: VerificationGate | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    observer_identity: VerifiedObserver | None = field(default=None, repr=False)
    persisted_at: float | None = None
    saved_profile: dict | None = field(default=None, repr=False)


def read_observer_code(payload) -> str | None:
    if isinstance(payload, str):
        code = payload.strip().upper()
        return code if re.fullmatch(r"[A-Z0-9-]{2,16}", code) and code not in {"NONE", "NULL", "UNDEFINED", "FALSE", "TRUE"} else None
    if isinstance(payload, dict):
        for key in ("obscode", "observer_code", "observerCode", "code"):
            if key in payload:
                code = read_observer_code(payload[key])
                if code:
                    return code
        for value in payload.values():
            if isinstance(value, dict):
                code = read_observer_code(value)
                if code:
                    return code
    return None


def saved_identity(saved: dict, max_age: float = OBSERVER_CACHE_SECONDS) -> VerifiedObserver | None:
    identity = saved.get("observer_identity")
    try:
        age = time.time() - identity["checked_at"]
        if identity["code"] != saved["observer_code"] or not 0 <= age < max_age:
            return None
        return VerifiedObserver(bytes.fromhex(identity["token_sha256"]), time.monotonic() - age, identity["code"], identity["payload"], max_age)
    except (KeyError, TypeError, ValueError):
        return None


class BrowserSessions:
    def __init__(self) -> None:
        self.sessions: dict[str, ConnectedBrowser] = {}
        self.playwright = None
        self.browser = None
        self.creation_lock = asyncio.Lock()
        self.restore_lock = asyncio.Lock()
        self.cleanup_task = None
        self.api_lock = asyncio.Lock()
        self.next_api_at = 0.0
        self.checks: dict[str, RecentChecks] = {}

    def recent_profile(self, session: ConnectedBrowser) -> dict | None:
        """The account as verified in this browser within REUSE_SECONDS."""
        checks = self.checks.get(session.token)
        if not checks or not checks.account:
            return None
        checked_at, profile = checks.account
        fresh = 0 <= time.monotonic() - checked_at < REUSE_SECONDS
        return profile if fresh and profile.get("observerCode") == session.observer_code else None

    def recent_setup(self, session: ConnectedBrowser, key: str):
        """What was remembered when this exact setup was verified within REUSE_SECONDS."""
        checks = self.checks.get(session.token)
        checked_at, setup = checks.setups.get(key, (None, None)) if checks else (None, None)
        return setup if checked_at is not None and 0 <= time.monotonic() - checked_at < REUSE_SECONDS else None

    def remember_setup(self, session: ConnectedBrowser, key: str, setup) -> None:
        setups = self.checks.setdefault(session.token, RecentChecks()).setups
        setups.pop(key, None)
        while len(setups) >= 32:
            del setups[next(iter(setups))]
        setups[key] = (time.monotonic(), setup)

    def forget_checks(self, session: ConnectedBrowser) -> None:
        self.checks.pop(session.token, None)

    async def close(self) -> None:
        if self.cleanup_task:
            self.cleanup_task.cancel()
        for session in list(self.sessions.values()):
            if session.verification:
                session.verification.close()
            await session.context.close()
        self.sessions.clear()
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()

    async def cleanup(self) -> None:
        while True:
            await asyncio.sleep(60)
            now = time.monotonic()
            for token, session in list(self.sessions.items()):
                idle_limit = IDLE_SECONDS if session.observer_code else 15 * 60
                if not session.lock.locked() and (now - session.touched_at > idle_limit or now - session.created_at > MAX_SECONDS):
                    await self.delete(token, session.owner_id)

    async def create(self, owner_id: UUID, expected_code: str | None, *, token: str | None = None, navigate: bool = True, storage_state: dict | None = None) -> ConnectedBrowser:
        async with stage("browser_start"), self.creation_lock:
            for session in list(self.sessions.values()):
                if session.owner_id == owner_id:
                    await self.delete(session.token, owner_id)
            if len(self.sessions) >= 8:
                raise SubmissionError(SubmissionStatus.REJECTED, "AAVSO connections are busy. Try again shortly.")
            if not self.browser or not self.browser.is_connected():
                if self.playwright:
                    await self.playwright.stop()
                self.playwright = await async_playwright().start()
                self.browser = await launch_browser(self.playwright)
            if not self.cleanup_task:
                self.cleanup_task = asyncio.create_task(self.cleanup())
            context = await self.browser.new_context(
                **({"storage_state": storage_state} if storage_state is not None else {}),
                accept_downloads=False,
                service_workers="block",
                locale="en-US",
                viewport=VIEWPORT,
                user_agent=f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{self.browser.version} Safari/537.36",
            )
            try:
                await restrict_browser_network(context)
                page = await context.new_page()
                page.set_default_timeout(20_000)
                token = token or secrets.token_urlsafe(48)
                session = ConnectedBrowser(token, owner_id, context, page, expected_code)
                if navigate:
                    await page.goto("https://apps.aavso.org/v2/accounts/settings/", wait_until="domcontentloaded", timeout=30_000)
            except BaseException:
                await context.close()
                raise
            self.sessions[token] = session
            return session

    async def persist(self, session: ConnectedBrowser, profile: dict) -> None:
        if not session.observer_code or session_storage.session_path(session.token) is None:
            return
        age = time.monotonic() - session.created_at
        state = await session.context.storage_state()
        identity = session.observer_identity
        # A digest of the live token, never the token itself.
        lookup = {"token_sha256": identity.token_digest.hex(), "code": identity.code, "payload": identity.payload,
                  "checked_at": time.time() - (time.monotonic() - identity.checked_at)
                  } if identity and identity.code == session.observer_code else None
        session_storage.save(session.token, {
            "owner_id": str(session.owner_id), "observer_code": session.observer_code,
            "expires_at": time.time() + min(MAX_SECONDS - age, IDLE_SECONDS),
            "created_at": time.time() - age, "profile": profile,
            "storage_state": state,
            **({"observer_identity": lookup} if lookup else {}),
        })
        session.persisted_at = time.monotonic()
        session.saved_profile = profile
        from . import credentials
        try:
            credentials.save_device(session.owner_id, state, lookup)
        except (OSError, ValueError):
            pass  # A remembered device is a convenience; the session itself is saved.

    async def restore(self, token: str, owner_id: UUID) -> tuple[ConnectedBrowser, dict | None]:
        # Warm sessions need neither a disk read nor a wait behind Chromium startup.
        if token in self.sessions:
            session = self.get(token, owner_id)
            return session, session.saved_profile
        async with self.restore_lock:
            if token in self.sessions:
                session = self.get(token, owner_id)
                return session, session.saved_profile
            saved = session_storage.load(token, str(owner_id))
            if saved is None:
                raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Your AAVSO session expired. Sign in again.")
            session = await self.create(owner_id, saved["observer_code"], token=token, navigate=False,
                                        storage_state=saved["storage_state"])
            session.observer_code = saved["observer_code"]
            session.created_at = time.monotonic() - max(0, time.time() - saved["created_at"])
            session.observer_identity = saved_identity(saved)
            session.saved_profile = saved["profile"]
            return session, session.saved_profile

    def get(self, token: str, owner_id: UUID) -> ConnectedBrowser:
        session = self.sessions.get(token)
        if session is None or session.owner_id != owner_id:
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Sign in to AAVSO again.")
        now = time.monotonic()
        idle_limit = IDLE_SECONDS if session.observer_code else 15 * 60
        if now - session.touched_at > idle_limit or now - session.created_at > MAX_SECONDS or session.page.is_closed():
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Your AAVSO session expired. Sign in again.")
        session.touched_at = now
        return session

    async def delete(self, token: str, owner_id: UUID) -> None:
        session_storage.delete(token, str(owner_id))
        session = self.sessions.get(token)
        if session and session.owner_id == owner_id:
            self.checks.pop(token, None)
            if session.verification:
                session.verification.cancel()
            async with session.lock:
                self.sessions.pop(token, None)
                if session.verification:
                    session.verification.close()
                await session.context.close()

    async def api_request(self, session: ConnectedBrowser, url: str, *, method: str = "GET",
                          progress: ProgressReporter | None = None, percent: int = 65,
                          message: str = "Contacting AAVSO", **kwargs):
        # AAVSO's documented API request interval is ten seconds.
        if self.api_lock.locked():
            report_progress(progress, percent, "Waiting for another AAVSO request to finish")
        # API pacing is independent of portal work. Drop the API lock
        # before rejoining the portal queue so the two locks cannot cycle.
        async with portal_idle(), stage("api_queue"), self.api_lock, stage("api_spacing"):
            delay = self.next_api_at - time.monotonic()
            while progress and delay > 0:
                report_progress(progress, percent, f"{message} in {math.ceil(delay)}s (AAVSO requires a pause between requests)")
                await asyncio.sleep(min(1, delay))
                delay = self.next_api_at - time.monotonic()
            if not progress and delay > 0:
                await asyncio.sleep(delay)
            report_progress(progress, percent, message)
            self.next_api_at = time.monotonic() + 10
            request_stage = "api_token" if url.endswith("/token/") else (
                "api_code_create" if method == "POST" else "api_code_read" if url.endswith("/obscode") else "api_other")
            async with stage(request_stage):
                return await session.context.request.fetch(url, method=method, timeout=20_000, **kwargs)

    @stage("exosite_login")
    async def renew_exosite_login(self, session: ConnectedBrowser, credentials: dict | None, *, progress=None) -> None:
        # Stale Auth0/portal state can send Exosite login into /v2/error/.
        # Complete app1's login in an isolated context, then bring back cookies.
        # No report or equipment is posted from this temporary browser page.
        report_progress(progress, 60, "Renewing AAVSO submission sign-in")
        context = await self.browser.new_context(
            viewport=VIEWPORT,
            user_agent=f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{self.browser.version} Safari/537.36",
        )
        previous_gate = session.verification
        gate = None
        try:
            await restrict_browser_network(context)
            # Remembered credentials permit a fully clean sign-in: even Auth0
            # cookies can contain the stale cross-application login state.
            cookies = [] if credentials else [cookie for cookie in await session.context.cookies()
                       if cookie["domain"].lstrip(".") == "auth.aavso.org"]
            if cookies:
                await context.add_cookies(cookies)
            page = await context.new_page()
            gate = VerificationGate(page, previous_gate.on_change if previous_gate else lambda _active: None)
            session.verification = gate
            await goto_aavso(page, AAVSO_EXOSITE_LOGIN_URL, wait_until="domcontentloaded", timeout=30_000)
            await finish_exosite_sign_in(page, credentials)
            await page.locator("form[enctype='multipart/form-data']").wait_for(state="visible", timeout=20_000)
            await session.context.add_cookies(await context.cookies())
            await goto_aavso(session.page, AAVSO_SUBMIT_URL, wait_until="domcontentloaded", timeout=30_000)
            await session.page.locator("form[enctype='multipart/form-data']").wait_for(state="visible", timeout=20_000)
        finally:
            if gate:
                gate.close()
            session.verification = previous_gate
            await context.close()

    async def submission_profile(self, session: ConnectedBrowser, *, progress=None, reuse: bool = False) -> dict:
        recent = self.recent_profile(session) if reuse else None
        if recent:
            return recent
        try:
            return await self.profile(session, include_equipment=False, progress=progress)
        except SubmissionError as exc:
            if exc.status != SubmissionStatus.INTERACTION_REQUIRED:
                raise
            from .credentials import load
            saved = load(session.owner_id)
            if not saved or saved["observer_code"] != session.expected_code:
                raise
            session.observer_identity = None
            report_progress(progress, 12, "Renewing your saved AAVSO login")
            await authenticate(session.page, saved["username"], saved["password"], progress)
            profile = await self.profile(session, include_equipment=False, progress=progress, after_login=True)
            await self.persist(session, profile)
            return profile

    @stage("portal_account")
    async def profile(self, session: ConnectedBrowser, *, include_equipment: bool = True, after_login: bool = False,
                      progress: ProgressReporter | None = None) -> dict:
        # Exosite uses app1_session; the v2 portal/API uses app2_session.
        # Following the normal portal SSO flow establishes its cookie in this
        # context before we ask the API for a token. Exosite login alone cannot.
        # authenticate() already navigated here. Reuse only that immediate
        # return, with the settings controls present and a fresh token check below.
        self.checks.setdefault(session.token, RecentChecks()).account = None
        if after_login and await account_settings_ready(session.page):
            await verify_if_needed(session.page)
        else:
            report_progress(progress, 65, "Opening your AAVSO account portal")
            await goto_aavso(session.page, AAVSO_SETTINGS_URL, wait_until="domcontentloaded", timeout=30_000)
        await require_aavso_navigation(session.page)
        try:
            await session.page.wait_for_url(
                re.compile(r"^https://apps\.aavso\.org/v2/accounts/settings/?(?:[?#].*)?$"),
                wait_until="domcontentloaded", timeout=30_000,
            )
        except PlaywrightTimeoutError as exc:
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED,
                                  "AAVSO account settings did not finish loading. Reconnect AAVSO and try again.") from exc
        # API requests use this browser context's live AAVSO cookies. The token
        # never leaves this service and is not persisted.
        response = await self.api_request(session, "https://apps.aavso.org/v2/api/token/", headers={"Accept": "application/json"},
                                          progress=progress, percent=68, message="Confirming your AAVSO account")
        try:
            token = (await response.json()).get("token")
        except Exception:
            token = None
        if not response.ok:
            session.observer_identity = None
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED,
                                  f"AAVSO could not authorize your account details (HTTP {response.status}). Try signing in again.")
        if not isinstance(token, str) or not token:
            session.observer_identity = None
            raise SubmissionError(SubmissionStatus.REJECTED, "AAVSO returned no usable API token. Try again later.")
        headers = {"Authorization": f"Token {token}", "Accept": "application/json"}
        # Keep the live token check above: cached identity must never authorize
        # an expired login or a different account. Only its observer lookup is
        # reused, within this browser, for a bounded time; no token is persisted.
        token_digest = hashlib.sha256(token.encode()).digest()
        identity = session.observer_identity
        if identity and identity.token_digest == token_digest and 0 <= time.monotonic() - identity.checked_at < identity.max_age:
            observer, code = identity.payload, identity.code
        else:
            session.observer_identity = None
            observer_response = await self.api_request(session, "https://apps.aavso.org/v2/api/accounts/obscode", headers=headers,
                                                       progress=progress, percent=72, message="Reading your observer code")
            try:
                observer = await observer_response.json()
            except Exception:
                observer = await observer_response.text()
            code = read_observer_code(observer) if observer_response.ok else None
            if not code and not session.expected_code and observer_response.status in {200, 404}:
                # Connect account authorizes registration of an observer code for
                # a new AAVSO observer through AAVSO's documented endpoint.
                created = await self.api_request(session, "https://apps.aavso.org/v2/api/accounts/obscode", method="POST", headers=headers,
                                                 progress=progress, percent=75, message="Requesting your observer code")
                if created.ok:
                    try:
                        observer = await created.json()
                    except Exception:
                        observer = await created.text()
                    code = read_observer_code(observer)
            identity = VerifiedObserver(token_digest, time.monotonic(), code, observer) if code else None
        if not code:
            await goto_aavso(session.page, "https://apps.aavso.org/v2/accounts/settings/", wait_until="domcontentloaded")
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "AAVSO did not issue an observer code. Request one under Observer Settings at AAVSO, then reconnect.")
        if session.expected_code and code != session.expected_code:
            session.observer_identity = None
            raise SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, f"This AAVSO account uses {code}; reconnect with the account for {session.expected_code}.")
        if session.observer_code and code != session.observer_code:
            session.observer_identity = None
            raise SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, "The AAVSO account changed. Reconnect before continuing.")
        equipment = []
        if include_equipment:
            equipment_response = await self.api_request(session, "https://apps.aavso.org/v2/api/equipment", headers=headers,
                                                        progress=progress, percent=78, message="Loading your AAVSO equipment")
            equipment = await equipment_response.json() if equipment_response.ok else []
        session.observer_code = code
        session.observer_identity = identity
        profile = {"observerCode": code, "observer": observer, "equipment": equipment}
        self.checks.setdefault(session.token, RecentChecks()).account = (time.monotonic(), profile)
        return profile
