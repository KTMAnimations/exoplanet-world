import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from app.browser import BrowserSessions
from app.timing import measure, stage


class StageTimingTests(IsolatedAsyncioTestCase):
    async def test_nested_stages_do_not_count_waits_twice_or_mix_concurrent_tasks(self):
        now = 0

        async def child():
            async with stage("child"):
                await asyncio.sleep(0)
            async with measure("registration"), stage("api_spacing"):
                await asyncio.sleep(0)

        with self.assertLogs("uvicorn.error", level="INFO") as logs, patch("app.timing.perf_counter", lambda: now):
            async with measure("upload") as sample:
                async with stage("site"):
                    now += 2
                    async with stage("person"):
                        now += 15
                        await asyncio.create_task(child())
                    now += 1
                async with stage("site"):
                    now += 4
                sample.outcome = "submitted"
        records = [json.loads(line.split("AAVSO_TIMING ")[1]) for line in logs.output]
        self.assertEqual([row["flow"] for row in records], ["registration", "upload"])
        self.assertEqual(records[1]["stages_ms"], {"other": 0, "site": 7000, "person": 15000})
        self.assertEqual(records[1]["total_ms"], 22000)
        self.assertEqual(records[1]["outcome"], "submitted")

    async def test_api_wait_and_response_are_separate_and_do_not_log_request_data(self):
        now = 0
        sessions = BrowserSessions()
        sessions.next_api_at = 9
        context = MagicMock()

        async def advance(seconds):
            nonlocal now
            now += seconds

        async def fetch(*args, **kwargs):
            await advance(1.5)
            raise ValueError("private error")

        context.request.fetch = AsyncMock(side_effect=fetch)
        with self.assertLogs("uvicorn.error", level="INFO") as logs, \
                patch("app.timing.perf_counter", lambda: now), patch("app.browser.time", SimpleNamespace(monotonic=lambda: now)), \
                patch("app.browser.asyncio.sleep", side_effect=advance), self.assertRaises(ValueError):
            async with measure("login"):
                await sessions.api_request(SimpleNamespace(context=context), "https://private.invalid/token/",
                                           headers={"Authorization": "private token"})
        self.assertNotIn("private", str(logs.output))
        row = json.loads(logs.output[0].split("AAVSO_TIMING ")[1])
        self.assertEqual(row["stages_ms"]["api_spacing"], 9000)
        self.assertEqual(row["stages_ms"]["api_token"], 1500)
        self.assertEqual(row["outcome"], "failed")
        self.assertEqual(row["total_ms"], 10500)

    async def test_cancellation_propagates_and_clears_the_sample(self):
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            with self.assertRaises(asyncio.CancelledError):
                async with measure("login"), stage("api_queue"):
                    raise asyncio.CancelledError()
            async with stage("other"):
                pass
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(json.loads(logs.output[0].split("AAVSO_TIMING ")[1])["outcome"], "cancelled")
