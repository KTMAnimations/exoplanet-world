from __future__ import annotations

import time
from dataclasses import dataclass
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


class ProgressStore:
    def __init__(self) -> None:
        self._values: dict[str, tuple[float, ProgressState]] = {}

    def set(self, job_id: UUID, percent: int, message: str, *, active: bool = True, interaction_required: bool = False, attempt_id: UUID | None = None, result=None, cancellable: bool = False, completed: tuple[str, ...] = ()) -> None:
        now = time.monotonic()
        self._values[str(job_id)] = (now, ProgressState(percent, message, active, interaction_required, attempt_id, result, active and cancellable, completed))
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
