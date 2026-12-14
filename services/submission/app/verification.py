"""Owner-controlled interaction with the SAME browser that encountered a challenge."""
from __future__ import annotations

import asyncio
import time
import weakref
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from playwright.async_api import Page

from urllib.parse import urlparse

from .automation import SubmissionError, require_aavso_navigation
from .models import SubmissionStatus
from .portal_queue import portal_idle
from .timing import stage

HUMAN_TIMEOUT_SECONDS = 15 * 60
_gates: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


class VerificationAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["click", "drag", "key", "text", "scroll", "continue", "cancel", "open"]
    url: str = Field(default="", max_length=2048)
    x: float = Field(default=0, ge=0, lt=1280)
    y: float = Field(default=0, ge=0, lt=800)
    end_x: float = Field(default=0, ge=0, lt=1280)
    end_y: float = Field(default=0, ge=0, lt=800)
    text: str = Field(default="", max_length=1024)
    key: Literal["Enter", "Tab", "Shift+Tab", "Backspace", "Delete", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Space"] = "Enter"
    delta: int = Field(default=0, ge=-800, le=800)


async def challenge_present(page: Page) -> bool:
    await require_aavso_navigation(page)
    if await page.locator('input[autocomplete="one-time-code"], input[name="code"], input[name="otp"]').first.is_visible():
        return True
    captcha = page.locator('div[data-captcha-sitekey], iframe[title*="challenge" i], iframe[title*="captcha" i], #captcha-container, #awswaf-captcha-container')
    if await captcha.count() and await captcha.first.is_visible():
        solved = await page.locator('textarea[name="g-recaptcha-response"], textarea[name="h-captcha-response"], input[name="captcha"]').evaluate_all("elements => elements.some(element => !!element.value)")
        if not solved:
            return True
    if (await page.title()).strip().lower() == "human verification":
        return True
    body = (await page.locator("body").inner_text(timeout=3000)).lower()
    return any(text in body for text in ("let's confirm you are human", "confirm that you are human", "verify you are human", "verify that you are human", "complete the security check"))


class VerificationGate:
    def __init__(self, page: Page, on_change: Callable[[bool], None]):
        self.page = page
        self.on_change = on_change
        self.active = False
        self.deadline = 0.0
        self.event = asyncio.Event()
        self.cancelled = False
        # A new account's own steps (the emailed link, AAVSO's profile form) rather than a security check.
        self.account = False
        self.input_lock = asyncio.Lock()
        _gates[page] = self

    @stage("person")
    async def wait(self, *, account: bool = False) -> None:
        if self.active:
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "AAVSO verification is already open.")
        self.event.clear()
        self.cancelled = False
        self.account = account
        self.active = True
        self.deadline = time.monotonic() + HUMAN_TIMEOUT_SECONDS
        self.on_change(True)
        try:
            await asyncio.wait_for(self.event.wait(), HUMAN_TIMEOUT_SECONDS)
            if self.cancelled:
                raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "AAVSO verification was cancelled.")
        except TimeoutError as exc:
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "AAVSO verification expired. Sign in again.") from exc
        finally:
            # Serialise the last human action before automation resumes.
            async with self.input_lock:
                self.active = False
                self.on_change(False)

    def require_active(self) -> None:
        if not self.active or time.monotonic() >= self.deadline:
            raise SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "There is no active AAVSO verification screen.")

    def cancel(self) -> None:
        if self.active:
            self.cancelled = True
            self.event.set()

    async def screenshot(self) -> bytes:
        async with self.input_lock:
            self.require_active()
            await require_aavso_navigation(self.page)
            # Password inputs on Auth0 must not be visible in snapshots.
            return await self.page.screenshot(type="jpeg", quality=75, full_page=False,
                mask=[self.page.locator('input[type="password"]')])

    async def act(self, command: VerificationAction) -> dict:
        async with self.input_lock:
            self.require_active()
            await require_aavso_navigation(self.page)
            if command.action == "cancel":
                self.cancel()
            elif command.action == "continue":
                await self.page.wait_for_load_state("domcontentloaded", timeout=10_000)
                if await challenge_present(self.page):
                    raise SubmissionError(SubmissionStatus.REJECTED, "Complete the AAVSO check in the screen below before continuing.")
                self.event.set()
            elif command.action == "open":
                # Only AAVSO's own emailed link, opened in the browser that created the account.
                target = urlparse(command.url.strip())
                host = (target.hostname or "").lower()
                if not self.account or target.scheme != "https" or not (host == "aavso.org" or host.endswith((".aavso.org", ".auth0.com"))):
                    raise SubmissionError(SubmissionStatus.REJECTED, "Paste the link from AAVSO's email, or open it in your own browser and choose Continue.")
                await self.page.goto(command.url.strip(), wait_until="domcontentloaded", timeout=30_000)
                await require_aavso_navigation(self.page)
            elif not self.account and not await challenge_present(self.page):
                raise SubmissionError(SubmissionStatus.REJECTED, "The check has finished. Choose Continue to resume the workflow.")
            elif command.action == "click":
                await self.page.mouse.click(command.x, command.y)
            elif command.action == "drag":
                await self.page.mouse.move(command.x, command.y)
                await self.page.mouse.down()
                try:
                    await self.page.mouse.move(command.end_x, command.end_y, steps=16)
                finally:
                    await self.page.mouse.up()
            elif command.action == "key":
                await self.page.keyboard.press(command.key)
            elif command.action == "text":
                await self.page.keyboard.insert_text(command.text)
            elif command.action == "scroll":
                await self.page.mouse.move(command.x, command.y)
                await self.page.mouse.wheel(0, command.delta)
            return {"ok": True}

    def close(self) -> None:
        self.cancel()
        if _gates.get(self.page) is self:
            _gates.pop(self.page, None)


def has_verification_gate(page: Page) -> bool:
    return page in _gates


async def verify_if_needed(page: Page) -> bool:
    gate = _gates.get(page)
    if gate and await challenge_present(page):
        async with portal_idle():
            await gate.wait()
        return True
    return False


async def account_step(page: Page) -> bool:
    """Hand a new account's own steps to its owner; False when no one is watching this browser."""
    gate = _gates.get(page)
    if not gate:
        return False
    async with portal_idle():
        await gate.wait(account=True)
    return True
