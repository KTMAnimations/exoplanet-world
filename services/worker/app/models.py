from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator


Pixel = Annotated[int, Field(ge=0, strict=True)]
PlanetName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80, pattern=r"^.+ [b-z]$")]


class ReductionSelection(BaseModel):
    reference_frame: str = Field(min_length=1, max_length=260)
    target: tuple[Pixel, Pixel]
    comparisons: list[tuple[Pixel, Pixel]] = Field(min_length=1, max_length=10)
    excluded_frames: list[str] = Field(default_factory=list, max_length=600)
    planet_name: PlanetName
    pixel_binning: str = Field(pattern=r"^[1-9][0-9]*x[1-9][0-9]*$")
    filter_name: str = Field(min_length=1, max_length=80)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    elevation: float = Field(ge=-500, le=10000, allow_inf_nan=False)
    filter_min_nm: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    filter_max_nm: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @field_validator("planet_name", "filter_name", mode="before")
    @classmethod
    def trim_names(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_choices(self):
        coordinates = [self.target, *self.comparisons]
        if len(set(coordinates)) != len(coordinates):
            raise ValueError("Select distinct target and comparison stars.")
        if (self.filter_min_nm is None) != (self.filter_max_nm is None):
            raise ValueError("Supply both filter wavelength bounds, or neither.")
        if self.filter_min_nm is not None and self.filter_min_nm >= self.filter_max_nm:
            raise ValueError("The minimum filter wavelength must be below the maximum.")
        if not self.planet_name.strip() or not self.filter_name.strip():
            raise ValueError("Confirm the planet and filter names.")
        return self


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    READY = "ready"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class FrameExclusionsRequest(BaseModel):
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    excluded_frames: list[Annotated[str, StringConstraints(min_length=1, max_length=260)]] = Field(max_length=600)


class ReferenceAidRequest(BaseModel):
    reference_file: str = Field(min_length=1, max_length=260)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    calibrated: bool = False
    api_key: str | None = Field(default=None, min_length=8, max_length=128, repr=False)


class PlateSolveRequest(ReferenceAidRequest):
    planet_name: PlanetName
    solver: Literal["auto", "astrometry.net", "astap"] = "astrometry.net"


class ComparisonSuggestionRequest(ReferenceAidRequest):
    planet_name: PlanetName
    target: tuple[Pixel, Pixel]
    filter_name: str = Field(min_length=1, max_length=80)
    method: Literal["aavso", "gaia", "hybrid"] = "hybrid"


class ReductionRequest(BaseModel):
    job_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{4,80}$")
    archive_path: str = Field(min_length=1, max_length=260)
    observer_code: str = Field(default="", max_length=16)
    inspect_only: bool = False
    selection: ReductionSelection | None = None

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
    selection: ReductionSelection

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
    residual_scatter_percent: float | None = None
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
