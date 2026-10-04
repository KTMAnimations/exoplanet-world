from enum import StrEnum

from pydantic import BaseModel, Field, field_validator


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    READY = "ready"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ReductionRequest(BaseModel):
    job_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{4,80}$")
    archive_path: str = Field(min_length=1, max_length=260)
    observer_code: str = Field(default="", max_length=16)
    inspect_only: bool = False

    @field_validator("archive_path")
    @classmethod
    def require_relative_archive(cls, value: str) -> str:
        if value.startswith("/") or ".." in value.split("/"):
            raise ValueError("archive_path must be a safe relative path")
        if not value.lower().endswith(".zip"):
            raise ValueError("archive_path must point to a ZIP file")
        return value

    @field_validator("observer_code")
    @classmethod
    def clean_observer_code(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if cleaned and not cleaned.replace("-", "").isalnum():
            raise ValueError("observer_code contains unsupported characters")
        return cleaned


class StartReductionRequest(BaseModel):
    observer_code: str = Field(min_length=2, max_length=16)

    @field_validator("observer_code")
    @classmethod
    def clean_observer_code(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned.replace("-", "").isalnum():
            raise ValueError("observer_code contains unsupported characters")
        return cleaned


class Artifact(BaseModel):
    path: str
    name: str
    kind: str
    size: int = Field(ge=0)


class QualityMetrics(BaseModel):
    status: str = "passed"
    residual_scatter_percent: float | None = None
    residual_scatter_limit_percent: float = 10.0
    comparison_star: str | None = None
    transit_depth_percent: float | None = None
    transit_depth_uncertainty_percent: float | None = None
    radius_ratio: float | None = None
    radius_ratio_uncertainty: float | None = None


class ReductionStatus(BaseModel):
    job_id: str
    state: JobState
    progress: int = Field(ge=0, le=100)
    message: str
    target: str | None = None
    telescope: str | None = None
    observed_at: str | None = None
    frame_count: int | None = None
    artifacts: list[Artifact] = Field(default_factory=list)
    quality: QualityMetrics | None = None
    error: str | None = None
    log_tail: str = ""


class ObservationMetadata(BaseModel):
    target: str
    telescope: str
    observed_at: str
    frame_count: int
    initialization_path: str


class ReductionResult(BaseModel):
    metadata: ObservationMetadata
    artifacts: list[Artifact]
    quality: QualityMetrics
