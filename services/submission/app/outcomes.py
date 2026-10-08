"""Durable submission outcomes; no credentials, cookies, or observation data."""
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from .models import SubmissionResponse
from .session_storage import root


def outcome_path(job_id: UUID) -> Path:
    return root().parent / 'submission-outcomes' / f'{job_id}.json'


def save_outcome(job_id: UUID, attempt_id: UUID, result: SubmissionResponse) -> None:
    path = outcome_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(f'.{uuid4().hex}.tmp')
    try:
        with open(temporary, 'x', opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            json.dump({'attempt_id': str(attempt_id), 'result': result.model_dump(mode='json')}, file)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_outcome(job_id: UUID):
    try:
        path = outcome_path(job_id)
        if path.stat().st_size > 8192:
            return None
        value = json.loads(path.read_text())
        return UUID(value['attempt_id']), SubmissionResponse.model_validate(value['result'])
    except (OSError, ValueError, KeyError, TypeError):
        return None
