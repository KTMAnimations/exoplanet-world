from __future__ import annotations

from enum import StrEnum
from pathlib import PurePosixPath
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class SubmissionStatus(StrEnum):
    SUBMITTED = "submitted"
    INVALID_CREDENTIALS = "invalid_credentials"
    INTERACTION_REQUIRED = "interaction_required"
    SETUP_MISMATCH = "setup_mismatch"
    REJECTED = "rejected"
    UNCERTAIN = "uncertain"
    CANCELLED = "cancelled"


class SubmissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    job_id: UUID
    attempt_id: UUID | None = None
    verify_only: bool = False
    prior_reports: dict[str, UUID] = Field(default_factory=dict)
    browser_session: str = Field(pattern=r"^[a-zA-Z0-9_-]{40,100}$")
    owner_id: UUID
    observer_code: str = Field(min_length=1, max_length=16)
    site_id: str | None = Field(default=None, max_length=64)
    telescope: str = Field(min_length=1, max_length=160)
    observatory: str = Field(min_length=1, max_length=160)
    equipment_id: str | None = Field(default=None, max_length=64)
    equipment_name: str | None = Field(default=None, max_length=160)
    report_path: str = Field(min_length=1, max_length=512)
    image_paths: list[str] = Field(min_length=1, max_length=4)

    @field_validator("report_path")
    @classmethod
    def validate_report_path(cls, value: str) -> str:
        return cls._safe_relative_path(value, {".txt"})

    @field_validator("image_paths")
    @classmethod
    def validate_image_paths(cls, values: list[str]) -> list[str]:
        cleaned = [cls._safe_relative_path(value, {".png", ".jpg", ".jpeg"}) for value in values]
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("image_paths must be unique")
        return cleaned

    @staticmethod
    def _safe_relative_path(value: str, extensions: set[str]) -> str:
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts or path.suffix.lower() not in extensions:
            raise ValueError("artifact path is not allowed")
        return path.as_posix()


class SubmissionResponse(BaseModel):
    status: SubmissionStatus
    message: str
    receipt_url: str | None = None
    search_unavailable: bool = False
    upload_acknowledged: bool = False


class SubmissionProgress(BaseModel):
    revision: int = 0
    completed: tuple[str, ...] = ()
    upload_acknowledged: bool = False
    percent: int = Field(ge=0, le=100)
    message: str
    active: bool
    interaction_required: bool = False
    cancellable: bool = False
    attempt_id: UUID | None = None
    result: SubmissionResponse | None = None
