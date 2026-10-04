from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from threading import Lock
from .models import Artifact, JobState, ReductionStatus


class JobStore:
    def __init__(self) -> None:
        work_root = Path(os.environ.get("EXORELAY_WORK_ROOT", "/work"))
        work_root.mkdir(parents=True, exist_ok=True)
        self.path = work_root / "jobs.sqlite3"
        self.lock = Lock()
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    progress INTEGER NOT NULL,
                    message TEXT NOT NULL,
                    target TEXT,
                    telescope TEXT,
                    observed_at TEXT,
                    frame_count INTEGER,
                    artifacts TEXT NOT NULL DEFAULT '[]',
                    error TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                UPDATE jobs
                   SET state = 'failed', message = 'Worker restarted before this reduction finished',
                       error = 'Interrupted by worker restart', updated_at = CURRENT_TIMESTAMP
                 WHERE state IN ('queued', 'running')
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def create(self, status: ReductionStatus) -> None:
        with self.lock, self._connect() as connection:
            try:
                connection.execute(
                    """
                    INSERT INTO jobs (job_id, state, progress, message, artifacts)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (status.job_id, status.state.value, status.progress, status.message, "[]"),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("Job already exists") from exc

    def update(self, job_id: str, **updates: object) -> ReductionStatus:
        allowed = {
            "state",
            "progress",
            "message",
            "target",
            "telescope",
            "observed_at",
            "frame_count",
            "artifacts",
            "error",
        }
        values: list[object] = []
        clauses: list[str] = []
        for key, value in updates.items():
            if key not in allowed:
                continue
            if isinstance(value, JobState):
                value = value.value
            if key == "artifacts":
                artifacts = value if isinstance(value, list) else []
                value = json.dumps(
                    [item.model_dump() if isinstance(item, Artifact) else item for item in artifacts]
                )
            clauses.append(f"{key} = ?")
            values.append(value)
        clauses.append("updated_at = CURRENT_TIMESTAMP")
        values.append(job_id)
        with self.lock, self._connect() as connection:
            connection.execute(f"UPDATE jobs SET {', '.join(clauses)} WHERE job_id = ?", values)
        status = self.get(job_id)
        if status is None:
            raise KeyError(job_id)
        return status

    def get(self, job_id: str) -> ReductionStatus | None:
        with self.lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        progress = row["progress"]
        message = row["message"]
        if row["state"] == JobState.RUNNING.value and progress < 94:
            log_path = self.path.parent / job_id / "exotic.log"
            try:
                with log_path.open("rb") as handle:
                    handle.seek(max(0, log_path.stat().st_size - 256 * 1024))
                    tail = handle.read().decode("utf-8", errors="replace")
                transformations = re.findall(r"Finding transformation (\d+) of (\d+)", tail)
                if transformations:
                    current, total = map(int, transformations[-1])
                    progress = max(progress, min(75, 20 + round(55 * current / total)))
                    message = f"Registering frame {current} of {total}"
                if "The Residual Standard Deviation is:" in tail:
                    progress = max(progress, 82)
                    message = "Selecting the comparison star"
                if "Best Comparison Star:" in tail:
                    progress = max(progress, 88)
                    message = "Fitting the light curve"
            except OSError:
                pass
        return ReductionStatus(
            job_id=row["job_id"],
            state=JobState(row["state"]),
            progress=progress,
            message=message,
            target=row["target"],
            telescope=row["telescope"],
            observed_at=row["observed_at"],
            frame_count=row["frame_count"],
            artifacts=[Artifact(**item) for item in json.loads(row["artifacts"] or "[]")],
            error=row["error"],
        )
