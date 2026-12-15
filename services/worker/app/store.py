from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import Iterator
from .models import Artifact, JobState, QualityMetrics, ReductionStatus
from .runner import quality_from_output
from .exotic_fit_progress import read_progress


class JobStore:
    def __init__(self) -> None:
        work_root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work")))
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
                    quality TEXT,
                    error TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(jobs)").fetchall()
            }
            if "quality" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN quality TEXT")
            connection.execute(
                """
                UPDATE jobs
                   SET state = 'failed', message = 'Worker restarted before this reduction finished',
                       error = 'Interrupted by worker restart', updated_at = CURRENT_TIMESTAMP
                 WHERE state IN ('queued', 'running')
                """
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        try:
            connection.row_factory = sqlite3.Row
            with connection:
                yield connection
        finally:
            connection.close()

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
            "quality",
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
            if key == "quality":
                value = json.dumps(value.model_dump() if isinstance(value, QualityMetrics) else value)
            reset_progress = updates.get("state") in {JobState.QUEUED, JobState.QUEUED.value}
            if key == "progress" and not reset_progress:
                clauses.append("progress = MAX(progress, ?)")
            else:
                clauses.append(f"{key} = ?")
            values.append(value)
        clauses.append("updated_at = CURRENT_TIMESTAMP")
        values.append(job_id)
        with self.lock, self._connect() as connection:
            connection.execute(f"UPDATE jobs SET {', '.join(clauses)} WHERE job_id = ? AND state <> 'cancelled'", values)
        status = self.get(job_id)
        if status is None:
            raise KeyError(job_id)
        return status

    def cancel(self, job_id: str) -> ReductionStatus | None:
        with self.lock, self._connect() as connection:
            connection.execute(
                """UPDATE jobs SET state = 'cancelled', message = 'Reduction cancelled',
                          error = NULL, artifacts = '[]', quality = NULL, updated_at = CURRENT_TIMESTAMP
                     WHERE job_id = ? AND state IN ('queued', 'running', 'ready')""",
                (job_id,),
            )
        return self.get(job_id)

    def return_to_review(self, job_id: str) -> ReductionStatus:
        with self.lock, self._connect() as connection:
            connection.execute(
                """UPDATE jobs SET state = 'ready', progress = 19,
                          message = 'Ready to edit observation', error = NULL,
                          artifacts = '[]', quality = NULL, updated_at = CURRENT_TIMESTAMP
                     WHERE job_id = ? AND state IN ('cancelled', 'failed')""",
                (job_id,),
            )
        status = self.get(job_id)
        if status is None:
            raise KeyError(job_id)
        return status

    def reopen(self, job_id: str) -> ReductionStatus:
        """Return a finished observation to its review. Its files stay until a new run archives them."""
        with self.lock, self._connect() as connection:
            connection.execute(
                """UPDATE jobs SET state = 'ready', progress = 19,
                          message = 'Ready to edit observation', error = NULL,
                          artifacts = '[]', quality = NULL, updated_at = CURRENT_TIMESTAMP
                     WHERE job_id = ? AND state = 'succeeded'""",
                (job_id,),
            )
        status = self.get(job_id)
        if status is None:
            raise KeyError(job_id)
        return status

    def queue_input_restore(self, job_id: str) -> ReductionStatus:
        with self.lock, self._connect() as connection:
            connection.execute("""UPDATE jobs SET state='queued', progress=0,
                message='Restoring observation inputs', error=NULL, updated_at=CURRENT_TIMESTAMP
                WHERE job_id=? AND state IN ('ready','failed','cancelled','succeeded')""", (job_id,))
        status = self.get(job_id)
        if status is None:
            raise KeyError(job_id)
        return status

    def delete_upload(self, job_id: str) -> None:
        with self.lock, self._connect() as connection:
            connection.execute(
                "DELETE FROM jobs WHERE job_id = ? AND state IN ('ready', 'failed', 'cancelled', 'succeeded')",
                (job_id,),
            )

    def get(self, job_id: str) -> ReductionStatus | None:
        with self.lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        progress = row["progress"]
        message = row["message"]
        log_tail = ""
        clean_tail = ""
        log_path = self.path.parent / job_id / "exotic.log"
        try:
            with log_path.open("rb") as handle:
                handle.seek(max(0, log_path.stat().st_size - 64 * 1024))
                raw_tail = handle.read().decode("utf-8", errors="replace")
            clean_tail = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", raw_tail)
            clean_tail = clean_tail.replace("\r", "\n")
            lines: list[str] = []
            for raw_line in clean_tail.splitlines():
                line = raw_line.rstrip()
                if not line.strip():
                    continue
                if re.fullmatch(r"Thinking\s+[|/\\-]\s+\.\.\.\s*", line):
                    line = "Thinking…"
                if not lines or lines[-1] != line:
                    lines.append(line)
            log_tail = "\n".join(lines[-60:])
        except OSError:
            pass
        # Upload inspection and science preparation have their own progress.
        # A retained reduction log must never turn either into a fitted run.
        if row["state"] == JobState.RUNNING.value and 20 <= progress < 94:
            def advance(candidate: int, description: str) -> None:
                nonlocal progress, message
                if candidate >= progress:
                    progress, message = candidate, description

            if "Checking " in clean_tail and " database" in clean_tail:
                advance(22, "Preparing EXOTIC reference data")
            if "Starting Reduction Process" in clean_tail:
                advance(26, "Starting the reduction")
            if "Dark subtracting images" in clean_tail:
                advance(28, "Calibrating science frames")
            startup = re.findall(r"^(?:EXOPLANET_WORLD|EXORELAY)_STAGE: (2[0-9])\t([^\n]{1,200})$", clean_tail, re.MULTILINE)
            if startup and progress < 30:
                percent, description = startup[-1]
                advance(max(progress, int(percent)), description)
            transformations = list(re.finditer(r"(?:Finding transformation|Pixel-aligning frame|Pixel-aligning images)[:\s]+(\d+)\s+of\s+(\d+)", clean_tail))
            if transformations:
                current, total = map(int, transformations[-1].groups())
                if 1 <= current <= total:
                    # The transformation log starts a frame. Its measurements
                    # are only complete when the registration iterator resumes.
                    done = current - 1
                    advance(30 + round(45 * done / total), f"Registered {done} of {total} frames")
            registered = list(re.finditer(r"^EXOPLANET_WORLD_STAGE: \d+\tRegistered (\d+) of (\d+) frames$", clean_tail, re.MULTILINE))
            if registered and (not transformations or registered[-1].start() > transformations[-1].start()):
                done, total = map(int, registered[-1].groups())
                if 0 <= done <= total and total:
                    advance(30 + round(45 * done / total), f"Registered {done} of {total} frames")
            # Worker initialization occurs inside the first frame's photometry.
            # Show that actual activity until a newer frame message supersedes it.
            workers = list(re.finditer(r"^EXOPLANET_WORLD_STAGE: 30\t(?!Registered )([^\n]{1,200})$", clean_tail, re.MULTILINE))
            if (workers and progress < 75
                    and (not transformations or workers[-1].start() > transformations[-1].start())
                    and (not registered or workers[-1].start() > registered[-1].start())):
                advance(max(progress, 30), workers[-1].group(1))
            candidates = read_progress(log_path.parent)
            if "Computing best comparison star" in clean_tail and not candidates:
                advance(78, "Selecting the comparison star")
            if "Best Comparison Star:" in clean_tail and not candidates:
                advance(82, "Comparison star selected")
            if "The Residual Standard Deviation is:" in clean_tail and not candidates:
                advance(83, "Evaluating EXOTIC photometry")
            if candidates and progress < 84:
                done, total = candidates
                advance(max(progress, min(83, 75 + round(8 * done / total))),
                        f"Testing photometry · {done} of {total} combinations")
            fit_values = re.findall(r"Z=.*?\(([0-9]+(?:\.[0-9]+)?)%\)", clean_tail)
            native_fit_values = re.findall(r"\[ultranest\] running\s+([0-9]+(?:\.[0-9]+)?)%", clean_tail)
            if native_fit_values:
                fit_values = native_fit_values
            if "Fitting a Light Curve Model" in clean_tail or fit_values:
                fit_percent = float(fit_values[-1]) if fit_values else 0
                progress = max(progress, min(92, 84 + round(8 * fit_percent / 100)))
                message = f"EXOTIC posterior fit · current pass {fit_percent:.0f}%"
            if "FINAL PLANETARY PARAMETERS" in clean_tail:
                advance(93, "Writing the final light curve")
            if progress > row["progress"] or (progress == row["progress"] and message != row["message"]):
                with self.lock, self._connect() as connection:
                    connection.execute(
                        """
                        UPDATE jobs
                           SET progress = MAX(progress, ?), message = ?, updated_at = CURRENT_TIMESTAMP
                         WHERE job_id = ? AND state = ?
                        """,
                        (progress, message, job_id, JobState.RUNNING.value),
                    )
        quality = QualityMetrics(**json.loads(row["quality"])) if row["quality"] else None
        if quality is None and row["state"] == JobState.SUCCEEDED.value:
            quality = quality_from_output(self.path.parent / row["job_id"] / "output")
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
            quality=quality,
            error=row["error"],
            log_tail=log_tail,
        )
