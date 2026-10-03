from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ReductionRequest(BaseModel):
    job_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{4,80}$")
    dataset_directory: str = Field(min_length=1, max_length=240)
    initialization: dict[str, Any]
    demo: bool = True

    @field_validator("dataset_directory")
    @classmethod
    def require_relative_directory(cls, value: str) -> str:
        if value.startswith("/") or ".." in value.split("/"):
            raise ValueError("dataset_directory must be a safe relative path")
        return value


class ReductionStatus(BaseModel):
    job_id: str
    state: JobState
    progress: int = Field(ge=0, le=100)
    message: str
    artifacts: list[str] = []
    error: str | None = None
