import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from app.browser import BrowserSessions
from app.portal_queue import PortalTurn, portal_idle
from app.receipts import search_page
from app.verification import VerificationGate, verify_if_needed


class PortalQueueTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.slot = asyncio.BoundedSemaphore(1)
        self.owner = uuid4()

    @asynccontextmanager
    async def turn(self, owner=None, code="OB1"):
        turn = PortalTurn(self.slot, owner or self.owner, code)
        try:
            await turn.acquire()
            yield
        finally:
            turn.close()

    async def visit(self, owner, code):
        async with self.turn(owner, code):
            self.assertTrue(self.slot.locked())

    async def test_two_observers_overlap_but_neither_identity_can_overlap_itself(self):
        from app.main import submission_lock
        self.slot = submission_lock
        entered = asyncio.Event()

        async def concurrent(owner, code):
            async with self.turn(owner, code):
                entered.set()

        async with self.turn():
            self.assertFalse(self.slot.locked())
            same_owner = asyncio.create_task(concurrent(self.owner, "OB2"))
            same_code = asyncio.create_task(concurrent(uuid4(), "ob1"))
            await asyncio.sleep(0)
            self.assertFalse(entered.is_set())
            async with asyncio.timeout(1):
                async with self.turn(uuid4(), "OB3"):
                    self.assertTrue(self.slot.locked())
                    self.assertFalse(entered.is_set())
            self.assertFalse(self.slot.locked())
        await asyncio.wait_for(asyncio.gather(same_owner, same_code), 1)
        self.assertTrue(entered.is_set())
        self.assertFalse(self.slot.locked())

    async def test_observer_and_owner_stay_reserved_while_others_can_work(self):
        async with self.turn():
            async with portal_idle():
                same_owner = asyncio.create_task(self.visit(self.owner, "OB2"))
                same_code = asyncio.create_task(self.visit(uuid4(), "ob1"))
                await asyncio.wait_for(self.visit(uuid4(), "OB3"), 1)
                self.assertFalse(same_owner.done())
                self.assertFalse(same_code.done())
            self.assertTrue(self.slot.locked())
        await asyncio.wait_for(asyncio.gather(same_owner, same_code), 1)
        self.assertFalse(self.slot.locked())

    async def test_search_retry_yields_the_slot_and_reacquires_before_the_get(self):
        attempts = []
        async def navigate(*_args, **_kwargs):
            self.assertTrue(self.slot.locked())
            attempts.append(True)
            return SimpleNamespace(ok=len(attempts) == 2, status=503, headers={})

        async def pause(seconds):
            self.assertEqual(seconds, 0.5)
            self.assertFalse(self.slot.locked())
            await asyncio.wait_for(self.visit(uuid4(), "OB2"), 1)

        async with self.turn():
            with patch("app.receipts.goto_aavso", side_effect=navigate), patch("app.receipts.asyncio", sleep=pause):
                await search_page(None, "https://apps.aavso.org/exosite/", None)
        self.assertEqual(len(attempts), 2)
        self.assertFalse(self.slot.locked())

    async def test_cancellation_during_reentry_cannot_unlock_another_observer(self):
        idle, resume, returning = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def first():
            async with self.turn():
                async with portal_idle():
                    idle.set()
                    await resume.wait()
                    returning.set()
                self.fail("A cancelled task must never reach the portal")

        task = asyncio.create_task(first())
        await asyncio.wait_for(idle.wait(), 1)
        async with self.turn(uuid4(), "OB2"):
            resume.set()
            await asyncio.wait_for(returning.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(self.slot.locked())
        await asyncio.wait_for(self.visit(self.owner, "OB1"), 1)

    async def test_child_tasks_and_nested_waits_cannot_release_an_extra_slot(self):
        async def child():
            async with portal_idle():
                self.assertTrue(self.slot.locked())

        async with self.turn():
            await asyncio.create_task(child())
            with self.assertRaises(ValueError):
                async with portal_idle(), portal_idle():
                    self.assertFalse(self.slot.locked())
                    raise ValueError()
            self.assertTrue(self.slot.locked())

    async def test_cancelled_partial_admission_leaves_the_account_available(self):
        other = uuid4()
        async with self.turn():
            waiting = asyncio.create_task(self.visit(other, "OB1"))
            await asyncio.sleep(0)
            waiting.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiting
            self.assertTrue(self.slot.locked())
            async with portal_idle():
                await asyncio.wait_for(self.visit(other, "OB2"), 1)

    async def test_api_wait_releases_portal_and_never_reverses_lock_order(self):
        browsers = BrowserSessions()
        session = SimpleNamespace(context=MagicMock())
        fetch = session.context.request.fetch = AsyncMock()
        await browsers.api_lock.acquire()
        waiting = asyncio.Event()

        async def first():
            async with self.turn():
                await browsers.api_request(session, "fixture", progress=lambda *_: waiting.set())
                self.assertTrue(self.slot.locked())

        task = asyncio.create_task(first())
        await asyncio.wait_for(waiting.wait(), 1)
        async with self.turn(uuid4(), "OB2"):
            fetch.assert_not_awaited()
            browsers.api_lock.release()
            #other api request must get pacing lock
            await asyncio.wait_for(browsers.api_lock.acquire(), 1)
            browsers.api_lock.release()
            fetch.assert_awaited_once()
            self.assertFalse(task.done())
        await asyncio.wait_for(task, 1)

    async def test_human_prompt_keeps_its_browser_and_yields_the_portal(self):
        page = MagicMock()
        prompted = asyncio.Event()
        gate = VerificationGate(page, lambda active: prompted.set() if active else None)
        self.addCleanup(gate.close)

        async def first():
            async with self.turn():
                self.assertTrue(await verify_if_needed(page))
                self.assertTrue(self.slot.locked())

        with patch("app.verification.challenge_present", return_value=True):
            task = asyncio.create_task(first())
            await asyncio.wait_for(prompted.wait(), 1)
            await asyncio.wait_for(self.visit(uuid4(), "OB2"), 1)
            self.assertTrue(gate.active)
            gate.event.set()
            await asyncio.wait_for(task, 1)
            self.assertFalse(gate.active)
