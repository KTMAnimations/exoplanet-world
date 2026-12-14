"""Exclusive wall time per AAVSO stage. Never record arguments, URLs or messages."""
from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from contextlib import asynccontextmanager
from contextvars import ContextVar
from time import perf_counter


class Sample:
    def __init__(self):
        self.task = asyncio.current_task()
        self.started = self.last = perf_counter()
        self.current = "other"
        self.elapsed = defaultdict(float)
        self.outcome = "complete"

    def switch(self, name):
        now = perf_counter()
        previous = self.current
        self.elapsed[previous] += now - self.last
        self.last, self.current = now, name
        return previous


_sample: ContextVar[Sample | None] = ContextVar("aavso_timing", default=None)


@asynccontextmanager
async def stage(name: str):
    """Use literal stage names only. Pause a parent while measuring a nested wait."""
    sample = _sample.get()
    if sample is None or sample.task is not asyncio.current_task():
        yield
        return
    previous = sample.switch(name)
    try:
        yield
    finally:
        sample.switch(previous)


@asynccontextmanager
async def measure(flow: str):
    sample = Sample()
    token = _sample.set(sample)
    try:
        yield sample
    except asyncio.CancelledError:
        sample.outcome = "cancelled"
        raise
    except Exception:
        sample.outcome = "failed"
        raise
    finally:
        _sample.reset(token)
        sample.switch("end")
        # One fixed-schema line per operation in the private service journal.
        # The Uvicorn application logger is enabled even with access logs off.
        logging.getLogger("uvicorn.error").info("AAVSO_TIMING %s", json.dumps({
            "flow": flow, "outcome": sample.outcome,
            "total_ms": round((sample.last - sample.started) * 1000),
            "stages_ms": {k: round(v * 1000) for k, v in sample.elapsed.items()},
        }, separators=(",", ":")))
