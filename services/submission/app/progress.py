from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, replace
from uuid import UUID
from .outcomes import load_outcome


@dataclass(frozen=True)
class ProgressState:
    percent: int
    message: str
    active: bool
    interaction_required: bool = False
    attempt_id: UUID | None = None
    result: object | None = None
    cancellable: bool = False
    completed: tuple[str, ...] = ()
    revision: int = 0


class ProgressStore:
    def __init__(self) -> None:
        self._values: dict[str, tuple[float, ProgressState]] = {}
        self._waiting: dict[str, set[asyncio.Event]] = {}

    def set(self, job_id: UUID, percent: int, message: str, *, active: bool = True, interaction_required: bool = False, attempt_id: UUID | None = None, result=None, cancellable: bool = False, completed: tuple[str, ...] = ()) -> None:
        now = time.monotonic()
        key = str(job_id)
        previous = self._values.get(key)
        revision = previous[1].revision if previous else 0
        state = ProgressState(percent, message, active, interaction_required, attempt_id, result, active and cancellable, completed, revision)
        if not previous or previous[1] != state:
            state = replace(state, revision=revision + 1)
            for event in self._waiting.pop(key, ()):
                event.set()
        self._values[key] = (now, state)
        expired = [key for key, (updated, _) in self._values.items() if now - updated > 3600]
        for key in expired:
            self._values.pop(key, None)

    def get(self, job_id: UUID) -> ProgressState | None:
        current = self._values.get(str(job_id))
        if current:
            return current[1]
        saved = load_outcome(job_id)
        if saved:
            attempt_id, result = saved
            return ProgressState(100, result.message, False, False, attempt_id, result)
        return None

    def clear(self) -> None:
        self._values.clear()
        for events in self._waiting.values():
            for event in events:
                event.set()
        self._waiting.clear()

    async def wait_for_change(self, job_id: UUID, revision: int, timeout: float) -> None:
        """Hold only a repeat read of the same active state. No portal request."""
        key = str(job_id)
        previous = self._values.get(key)
        if not previous or not previous[1].active or previous[1].revision != revision:
            return
        event = asyncio.Event()
        listeners = self._waiting.setdefault(key, set())
        listeners.add(event)
        try:
            async with asyncio.timeout(timeout):
                await event.wait()
        except TimeoutError:
            pass
        finally:
            listeners.discard(event)
            if not listeners and self._waiting.get(key) is listeners:
                self._waiting.pop(key)
