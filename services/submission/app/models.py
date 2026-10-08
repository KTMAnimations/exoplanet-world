from __future__ import annotations

from enum import StrEnum
from pathlib import PurePosixPath
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


class SubmissionStatus(StrEnum):
    SUBMITTED = "submitted"
    INVALID_CREDENTIALS = "invalid_credentials"
    INTERACTION_REQUIRED = "interaction_required"
    SETUP_MISMATCH = "setup_mismatch"
    REJECTED = "rejected"
    UNCERTAIN = "uncertain"


class SubmissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    job_id: UUID
    attempt_id: UUID | None = None
    verify_only: bool = False
    username: str | None = Field(default=None, min_length=3, max_length=254)
    password: SecretStr | None = Field(default=None, min_length=1, max_length=512)
    browser_session: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{40,100}$")
    owner_id: UUID | None = None
    observer_code: str | None = Field(default=None, max_length=16)
    site_id: str | None = Field(default=None, max_length=64)
    telescope: str = Field(min_length=1, max_length=160)
    observatory: str = Field(min_length=1, max_length=160)
    equipment_id: str | None = Field(default=None, max_length=64)
    equipment_name: str | None = Field(default=None, max_length=160)
    report_path: str = Field(min_length=1, max_length=512)
    image_paths: list[str] = Field(min_length=1, max_length=4)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "@" not in value or any(character.isspace() for character in value):
            raise ValueError("username must be an email address")
        return value.lower()

    @model_validator(mode="after")
    def require_authentication(self):
        if self.browser_session:
            if not self.owner_id or not self.observer_code:
                raise ValueError("Connected browser submission requires its owner and observer code")
        else:
            raise ValueError("Submission requires a verified connected AAVSO browser session")
        return self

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


class SubmissionProgress(BaseModel):
    percent: int = Field(ge=0, le=100)
    message: str
    active: bool
    interaction_required: bool = False
    attempt_id: UUID | None = None
    result: SubmissionResponse | None = None
