from __future__ import annotations

import time
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class ProgressState:
    percent: int
    message: str
    active: bool


class ProgressStore:
    def __init__(self) -> None:
        self._values: dict[str, tuple[float, ProgressState]] = {}

    def set(self, job_id: UUID, percent: int, message: str, *, active: bool = True) -> None:
        now = time.monotonic()
        self._values[str(job_id)] = (now, ProgressState(percent, message, active))
        expired = [key for key, (updated, _) in self._values.items() if now - updated > 3600]
        for key in expired:
            self._values.pop(key, None)

    def get(self, job_id: UUID) -> ProgressState | None:
        current = self._values.get(str(job_id))
        return current[1] if current else None

    def clear(self) -> None:
        self._values.clear()
