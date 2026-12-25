from enum import StrEnum
from .catalog_targets import PLANET_NAME_PATTERN
from typing import Annotated, Literal, Any

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator


Pixel = Annotated[int, Field(ge=0, strict=True)]
PlanetName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80, pattern=PLANET_NAME_PATTERN)]


class PublishedTransitRequest(BaseModel):
    planet_name: PlanetName
    report: str = Field(max_length=5 * 1024 * 1024)
    params: str | None = Field(default=None, max_length=128 * 1024)
    curve: str | None = Field(default=None, max_length=5 * 1024 * 1024)
    catalog: bool = True
    refresh: bool = False


class PlanetParameterSource(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    url: str = Field(max_length=1500, pattern=r"^https://")
    column: str = Field(min_length=1, max_length=150)
    retrieved_at: str = Field(min_length=1, max_length=80)
    note: str | None = Field(default=None, max_length=300)


class ReductionSelection(BaseModel):
    planetary_parameters: dict[str, Any] | None = None
    planetary_parameter_sources: dict[str, PlanetParameterSource] | None = Field(default=None, max_length=26)
    pixel_scale: float | None = Field(default=None, gt=0, lt=1000, allow_inf_nan=False)
    reference_frame: str = Field(min_length=1, max_length=260)
    target: tuple[Pixel, Pixel]
    comparisons: list[tuple[Pixel, Pixel]] = Field(min_length=1, max_length=10)
    excluded_frames: list[str] = Field(default_factory=list, max_length=10000)
    planet_name: PlanetName
    pixel_binning: str = Field(pattern=r"^[1-9][0-9]*x[1-9][0-9]*$")
    filter_name: str = Field(min_length=1, max_length=80)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    elevation: float = Field(ge=-500, le=10000, allow_inf_nan=False)
    filter_min_nm: float | None = Field(default=None, ge=200, le=4000, allow_inf_nan=False)
    filter_max_nm: float | None = Field(default=None, ge=200, le=4000, allow_inf_nan=False)
    green_channel_confirmed: bool = False
    # An observer-chosen mid-transit prior (BJD_TDB) for a confirmed planet; every other parameter stays NASA's.
    mid_transit: float | None = Field(default=None, gt=2400000, lt=2500000, allow_inf_nan=False)
    mid_transit_uncertainty: float | None = Field(default=None, gt=0, le=1, allow_inf_nan=False)
    mid_transit_source: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")
    # The period published with that time, when NASA's entry pairs the time with another paper's period.
    mid_transit_period: float | None = Field(default=None, gt=0, le=100000, allow_inf_nan=False)
    mid_transit_period_uncertainty: float | None = Field(default=None, gt=0, le=1, allow_inf_nan=False)

    @field_validator("planet_name", "filter_name", mode="before")
    @classmethod
    def trim_names(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_choices(self):
        if self.planetary_parameters is not None:
            from .planet_parameters import validate_parameters
            self.planetary_parameters = validate_parameters(self.planetary_parameters, self.planet_name)
        if self.planetary_parameter_sources:
            from .planet_parameters import FIELDS
            allowed = {field["name"] for field in FIELDS}
            if not self.planetary_parameters or any(key not in allowed or self.planetary_parameters.get(key) is None for key in self.planetary_parameter_sources):
                raise ValueError("Catalog sources must describe the supplied fit parameters.")
        chosen = [self.mid_transit is not None, self.mid_transit_uncertainty is not None, self.mid_transit_source is not None]
        if any(chosen) and (not all(chosen) or self.planetary_parameters is not None):
            raise ValueError("A chosen mid-transit time needs its uncertainty and source, and a confirmed planet.")
        if (self.mid_transit_period is None) != (self.mid_transit_period_uncertainty is None) or (self.mid_transit_period is not None and not all(chosen)):
            raise ValueError("A chosen period needs its uncertainty and the mid-transit time published with it.")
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


class LocalResultRequest(BaseModel):
    archive_path: str = Field(pattern=r"^[a-f0-9-]{36}/local-[a-f0-9-]{36}\.zip$")
    attempt: str = Field(pattern=r"^[a-f0-9-]{36}$")
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    observer_code: str = Field(pattern=r"^[A-Za-z0-9-]{2,16}$")


class FrameExclusionsRequest(BaseModel):
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    excluded_frames: list[Annotated[str, StringConstraints(min_length=1, max_length=260)]] = Field(max_length=10000)


class ReferenceAidRequest(BaseModel):
    reference_file: str = Field(min_length=1, max_length=260)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    calibrated: bool = False
    api_key: str | None = Field(default=None, min_length=8, max_length=128, repr=False)


class CatalogRetryRequest(ReferenceAidRequest):
    planet_name: PlanetName


class TargetCheckRequest(ReferenceAidRequest):
    target: tuple[Pixel, Pixel]


class PlateSolveRequest(CatalogRetryRequest):
    force: bool = False
    solver: Literal["auto", "astrometry.net", "astap", "local-astrometry.net"] = "auto"


class ComparisonSuggestionRequest(ReferenceAidRequest):
    planet_name: PlanetName
    target: tuple[Pixel, Pixel]
    filter_name: str = Field(min_length=1, max_length=80)
    method: Literal["aavso", "gaia", "hybrid"] = "hybrid"
    # Check the suggested stars on an even spread of the retained frames instead of every one.
    spread_frames: bool = False


class ComparisonDiagnosticsRequest(BaseModel):
    reference_file: str = Field(min_length=1, max_length=260)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    target: tuple[Pixel, Pixel]
    comparisons: list[tuple[Pixel, Pixel]] = Field(min_length=1, max_length=10)
    excluded_frames: list[Annotated[str, StringConstraints(min_length=1, max_length=260)]] = Field(default_factory=list, max_length=10000)
    spread_frames: bool = False

    @model_validator(mode="after")
    def distinct_stars(self):
        if len(set([self.target, *self.comparisons])) != len(self.comparisons) + 1:
            raise ValueError("Choose distinct target and comparison stars")
        return self


class ReductionRequest(BaseModel):
    job_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{4,80}$")
    archive_path: str = Field(min_length=1, max_length=260)
    observer_code: str = Field(default="", max_length=16)
    # The site account asking: its downloads run one at a time.
    account: str = Field(default="", pattern=r"^[a-fA-F0-9-]{0,64}$")
    inspect_only: bool = False
    microobservatory_run: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    lco_run: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    lco_query: dict[str, str] | None = None
    liverpool_run: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    liverpool_query: dict[str, str] | None = None
    archive_provider: Literal["eso", "noirlab"] | None = None
    archive_run: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    archive_query: dict[str, str] | None = None
    selection: ReductionSelection | None = None
    refit: dict | None = None

    @model_validator(mode="after")
    def archive_source(self):
        if self.archive_run or self.archive_provider or self.archive_query is not None:
            if (not self.archive_run or not self.archive_provider or not self.archive_query or not self.inspect_only
                    or self.liverpool_run or self.lco_run or self.microobservatory_run
                    or self.liverpool_query is not None or self.lco_query is not None):
                raise ValueError("Choose one archive source and review it before reduction")
            from .raw_archives import query
            self.archive_query = query(self.archive_provider, self.archive_query)
        if self.liverpool_run:
            if self.lco_run or self.microobservatory_run or not self.inspect_only or not self.liverpool_query or set(self.liverpool_query) != {"target", "night", "instrument"}:
                raise ValueError("Choose one archive source and review it before reduction")
            from .liverpool import query
            self.liverpool_query = query(**self.liverpool_query)
        elif self.liverpool_query is not None:
            raise ValueError("Select a Liverpool sequence before importing")
        if self.lco_run:
            if (self.microobservatory_run or not self.inspect_only or not self.lco_query
                    or not {"target", "start", "end"} <= set(self.lco_query)
                    or set(self.lco_query) - {"target", "start", "end", "request_id", "camera", "filter", "site", "telescope_id", "page", "grouping"}):
                raise ValueError("Choose one archive source and review it before reduction")
            from .lco import query
            self.lco_query = query(**self.lco_query)
        elif self.lco_query is not None:
            raise ValueError("Select an LCO sequence before importing")
        return self

    @field_validator("archive_path")
    @classmethod
    def require_relative_archive(cls, value: str) -> str:
        if value.startswith("/") or ".." in value.split("/"):
            raise ValueError("archive_path must be a safe relative path")
        if not value.lower().endswith((".zip", ".txt")):
            raise ValueError("archive_path must point to a ZIP or EXOTIC report")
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


class RefitSettings(BaseModel):
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    elevation: float = Field(ge=-500, le=10000, allow_inf_nan=False)
    telescope: str = Field(min_length=1, max_length=100)
    observatory: str = Field(default="", max_length=100)
    width: int = Field(gt=0, le=50000)
    height: int = Field(gt=0, le=50000)
    exposure: float = Field(gt=0, le=86400, allow_inf_nan=False)
    omega: float = Field(ge=0, le=360, allow_inf_nan=False)
    stellar: dict[str, float]
    # An observer-chosen mid-transit prior, in BJD_TDB, replacing the report's fitted value. EXOTIC still fits it.
    mid_transit: float | None = Field(default=None, gt=2400000, lt=2500000, allow_inf_nan=False)
    mid_transit_uncertainty: float | None = Field(default=None, gt=0, le=1, allow_inf_nan=False)
    mid_transit_source: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")

    @model_validator(mode="after")
    def complete_mid_transit(self):
        supplied = [self.mid_transit is not None, self.mid_transit_uncertainty is not None, self.mid_transit_source is not None]
        if any(supplied) and not all(supplied):
            raise ValueError("Give the mid-transit time, its uncertainty and its source together")
        return self

    @field_validator("stellar")
    @classmethod
    def validate_stellar(cls, values):
        import math
        required = {"ra", "dec", "st_teff", "st_tefferr1", "st_tefferr2", "st_met", "st_meterr1", "st_meterr2", "st_logg", "st_loggerr1", "st_loggerr2"}
        if set(values) != required or not all(math.isfinite(value) for value in values.values()):
            raise ValueError("Supply finite stellar parameters, coordinates and uncertainties")
        if not 0 <= values["ra"] < 360 or not -90 <= values["dec"] <= 90 or not 100 <= values["st_teff"] <= 100000:
            raise ValueError("Stellar coordinates or temperature are outside their valid ranges")
        if not -10 <= values["st_met"] <= 5 or not -1 <= values["st_logg"] <= 10:
            raise ValueError("Stellar metallicity or surface gravity is outside its valid range")
        if any(values[key] < 0 for key in required if "err" in key):
            raise ValueError("Enter uncertainty magnitudes as nonnegative numbers")
        return values


class StartRefitRequest(BaseModel):
    observer_code: str = Field(min_length=2, max_length=16, pattern=r"^[A-Z0-9-]+$")
    settings: RefitSettings


class FilterRefitRequest(BaseModel):
    observer_code: str = Field(min_length=2, max_length=16, pattern=r"^[A-Z0-9-]+$")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class Artifact(BaseModel):
    path: str
    name: str
    kind: str
    size: int = Field(ge=0)
    sha256: str | None = None


class QualityMetrics(BaseModel):
    residual_scatter_percent: float | None = None
    comparison_star: str | None = None
    transit_depth_percent: float | None = None
    transit_depth_uncertainty_percent: float | None = None
    radius_ratio: float | None = None
    radius_ratio_uncertainty: float | None = None
    # EXOTIC predicted no mid-transit within the frames and its fit did not place one there.
    transit_outside_frames: bool = False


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
