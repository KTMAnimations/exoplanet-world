from __future__ import annotations

import asyncio
import base64
import re
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse
from uuid import UUID

from playwright.async_api import BrowserContext, Page, async_playwright

from .automation import ALLOWED_NAVIGATION_HOSTS, SubmissionError, launch_browser, restrict_browser_network
from .models import SubmissionStatus

VIEWPORT = {"width": 1280, "height": 800}
IDLE_SECONDS = 4 * 60 * 60
MAX_SECONDS = 12 * 60 * 60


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
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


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


class BrowserSessions:
    def __init__(self) -> None:
        self.sessions: dict[str, ConnectedBrowser] = {}
        self.playwright = None
        self.browser = None
        self.creation_lock = asyncio.Lock()
        self.cleanup_task = None
        self.api_lock = asyncio.Lock()
        self.next_api_at = 0.0

    async def close(self) -> None:
        if self.cleanup_task:
            self.cleanup_task.cancel()
        for session in list(self.sessions.values()):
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

    async def create(self, owner_id: UUID, expected_code: str | None, *, viewport_width: int = 1280) -> ConnectedBrowser:
        async with self.creation_lock:
            for session in list(self.sessions.values()):
                if session.owner_id == owner_id:
                    await self.delete(session.token, owner_id)
            if len(self.sessions) >= 8:
                raise SubmissionError(SubmissionStatus.REJECTED, "The connected browsers are busy. Try again shortly.")
            if not self.browser or not self.browser.is_connected():
                if self.playwright:
                    await self.playwright.stop()
                self.playwright = await async_playwright().start()
                self.browser = await launch_browser(self.playwright)
            if not self.cleanup_task:
                self.cleanup_task = asyncio.create_task(self.cleanup())
            context = await self.browser.new_context(
                accept_downloads=False,
                service_workers="block",
                locale="en-US",
                viewport={"width": viewport_width, "height": VIEWPORT["height"]},
                user_agent=f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{self.browser.version} Safari/537.36",
            )
            await restrict_browser_network(context)
            page = await context.new_page()
            page.set_default_timeout(20_000)
            token = secrets.token_urlsafe(48)
            session = ConnectedBrowser(token, owner_id, context, page, expected_code)
            try:
                await page.goto("https://apps.aavso.org/v2/accounts/settings/", wait_until="domcontentloaded", timeout=30_000)
            except Exception:
                await context.close()
                raise
            self.sessions[token] = session
            return session

    def get(self, token: str, owner_id: UUID) -> ConnectedBrowser:
        session = self.sessions.get(token)
        if session is None or session.owner_id != owner_id:
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Reconnect your AAVSO browser session.")
        now = time.monotonic()
        idle_limit = IDLE_SECONDS if session.observer_code else 15 * 60
        if now - session.touched_at > idle_limit or now - session.created_at > MAX_SECONDS or session.page.is_closed():
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Your AAVSO session expired. Sign in again.")
        session.touched_at = now
        return session

    async def delete(self, token: str, owner_id: UUID) -> None:
        session = self.sessions.get(token)
        if session and session.owner_id == owner_id:
            async with session.lock:
                self.sessions.pop(token, None)
                await session.context.close()

    async def snapshot(self, session: ConnectedBrowser) -> dict:
        async with session.lock:
            host = urlparse(session.page.url).hostname
            if host not in ALLOWED_NAVIGATION_HOSTS:
                raise SubmissionError(SubmissionStatus.REJECTED, "The connected browser left AAVSO. Reconnect to continue.")
            logged_in = host == "apps.aavso.org" and "/login" not in urlparse(session.page.url).path
            if logged_in and await session.page.locator('a[href^="/accounts/login/"]').count():
                logged_in = False
            screenshot = await session.page.screenshot(type="jpeg", quality=70, timeout=8_000)
            viewport = session.page.viewport_size or VIEWPORT
            return {
                "image": base64.b64encode(screenshot).decode("ascii"),
                "width": viewport["width"],
                "height": viewport["height"],
                "host": host,
                "loggedIn": logged_in,
                "connected": session.observer_code is not None,
            }

    async def action(self, session: ConnectedBrowser, action: dict) -> None:
        async with session.lock:
            if urlparse(session.page.url).hostname not in ALLOWED_NAVIGATION_HOSTS:
                raise SubmissionError(SubmissionStatus.REJECTED, "The connected browser left AAVSO.")
            kind = action["type"]
            if kind == "click":
                await session.page.mouse.click(action["x"], action["y"])
            elif kind == "text":
                await session.page.keyboard.insert_text(action["text"])
            elif kind == "key":
                await session.page.keyboard.press(action["key"])
            elif kind == "scroll":
                await session.page.mouse.wheel(action.get("delta_x", 0), action.get("delta_y", 0))
            elif kind == "settings":
                await session.page.goto("https://apps.aavso.org/v2/accounts/settings/", wait_until="domcontentloaded")
            elif kind == "reload":
                await session.page.reload(wait_until="domcontentloaded")

    async def api_request(self, session: ConnectedBrowser, url: str, *, method: str = "GET", **kwargs):
        # AAVSO's documented API request interval is ten seconds.
        async with self.api_lock:
            delay = self.next_api_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self.next_api_at = time.monotonic() + 10
            return await session.context.request.fetch(url, method=method, timeout=20_000, **kwargs)

    async def profile(self, session: ConnectedBrowser, *, include_equipment: bool = True) -> dict:
        # API requests use this browser context's live AAVSO cookies. The token
        # never leaves this service and is not persisted.
        response = await self.api_request(session, "https://apps.aavso.org/v2/api/token/", headers={"Accept": "application/json"})
        try:
            token = (await response.json()).get("token")
        except Exception:
            token = None
        if not response.ok or not isinstance(token, str) or not token:
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "Finish signing into AAVSO in the connected browser.")
        headers = {"Authorization": f"Token {token}", "Accept": "application/json"}
        observer_response = await self.api_request(session, "https://apps.aavso.org/v2/api/accounts/obscode", headers=headers)
        try:
            observer = await observer_response.json()
        except Exception:
            observer = await observer_response.text()
        code = read_observer_code(observer) if observer_response.ok else None
        if not code and not session.expected_code and observer_response.status in {200, 404}:
            # Connect account authorizes registration of an observer code for
            # a new AAVSO observer through AAVSO's documented endpoint.
            created = await self.api_request(session, "https://apps.aavso.org/v2/api/accounts/obscode", method="POST", headers=headers)
            if created.ok:
                try:
                    observer = await created.json()
                except Exception:
                    observer = await created.text()
                code = read_observer_code(observer)
        if not code:
            await session.page.goto("https://apps.aavso.org/v2/accounts/settings/", wait_until="domcontentloaded")
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "In this AAVSO window, request your Observer Code under Observer Settings, then continue.")
        if session.expected_code and code != session.expected_code:
            raise SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, f"This AAVSO account uses {code}; reconnect with the account for {session.expected_code}.")
        if session.observer_code and code != session.observer_code:
            raise SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, "The AAVSO account changed. Reconnect before continuing.")
        equipment = []
        if include_equipment:
            equipment_response = await self.api_request(session, "https://apps.aavso.org/v2/api/equipment", headers=headers)
            equipment = await equipment_response.json() if equipment_response.ok else []
        session.observer_code = code
        return {"observerCode": code, "observer": observer, "equipment": equipment}
