from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SearchConfig(StrictModel):
    min_period: float = Field(default=0.75, ge=0.1, le=100)
    max_period: float = Field(default=15, ge=0.2, le=100)
    durations_hours: list[float] = Field(default_factory=lambda: [1, 2, 4], min_length=1, max_length=12)
    frequency_factor: float = Field(default=1, ge=0.25, le=2)
    max_trials: int = Field(default=5_000_000, ge=100, le=10_000_000)
    min_points: int = Field(default=30, ge=12, le=1000)
    min_band_points: int = Field(default=5, ge=3, le=100)
    detrending: Literal["band_median", "band_linear"] = "band_median"
    snr_threshold: float = Field(default=7, ge=0, le=100)
    min_events: int = Field(default=3, ge=2, le=10)
    min_nights: int = Field(default=2, ge=1, le=10)
    min_in_transit: int = Field(default=5, ge=3, le=100)
    max_single_event_fraction: float = Field(default=0.8, gt=0, le=1)
    top_peaks: int = Field(default=5, ge=1, le=10)

    @model_validator(mode="after")
    def physical_grid(self):
        if self.max_period <= self.min_period:
            raise ValueError("Maximum period must exceed minimum period")
        if any(not 0.1 <= d <= 24 for d in self.durations_hours):
            raise ValueError("Durations must be between 0.1 and 24 hours")
        if max(self.durations_hours) / 24 >= self.min_period / 4:
            raise ValueError("Durations must be shorter than one quarter of the minimum period")
        self.durations_hours = sorted(set(self.durations_hours))
        return self


class Target(StrictModel):
    # Catalogue identifiers exceed JavaScript's exact integer range.
    object_id: str | None = None
    host: str = Field(min_length=1, max_length=120)
    signal_name: str | None = Field(default=None, max_length=120)
    ra: float | None = Field(default=None, ge=0, lt=360)
    dec: float | None = Field(default=None, ge=-90, le=90)
    label: Literal["unlabelled", "confirmed", "candidate", "false_positive"] = "unlabelled"
    period: float | None = Field(default=None, gt=0, le=10000)
    epoch_bjd_tdb: float | None = Field(default=None, ge=2400000, le=2600000)
    duration_hours: float | None = Field(default=None, gt=0, le=100)
    depth_ppm: float | None = Field(default=None, gt=0, le=1_000_000)
    reference: str | None = Field(default=None, max_length=1000)
    timing_reference: str | None = Field(default=None, max_length=1000)
    catalog_snapshot_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @field_validator("object_id")
    @classmethod
    def identifier(cls, value):
        if value is not None and (not re.fullmatch(r"[0-9]{1,19}", value) or int(value) >= 2**63):
            raise ValueError("Use a decimal Rubin objectId string")
        return value

    @model_validator(mode="after")
    def coordinates_and_truth(self):
        if (self.ra is None) != (self.dec is None):
            raise ValueError("Supply both coordinates")
        if self.object_id is None and self.ra is None:
            raise ValueError("Supply an objectId or coordinates")
        if self.label != "unlabelled" and (self.period is None or not self.reference):
            raise ValueError("Labelled signals require a published period and reference")
        if self.epoch_bjd_tdb is not None and not self.timing_reference:
            raise ValueError("An epoch requires its original time-system/reference provenance")
        return self


class ExperimentConfig(StrictModel):
    mode: Literal["demo", "smoke", "search", "benchmark"] = "demo"
    release: Literal["dp2"] = "dp2"
    targets: list[Target] = Field(default_factory=list, max_length=1000)
    search: SearchConfig = Field(default_factory=SearchConfig)
    variant_snr_thresholds: dict[Literal["band_median", "band_linear"], float] = Field(default_factory=dict)
    injections_per_host: int = Field(default=8, ge=0, le=32)
    seed: int = Field(default=1729, ge=0, le=2**31 - 1)
    split: Literal["development", "tuning", "sealed"] = "development"
    # A sealed run must reference an independently frozen development/tuning plan.
    frozen_plan_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    max_query_rows: int = Field(default=20000, ge=100, le=100000)
    max_runtime_seconds: int = Field(default=7200, ge=60, le=86400)

    @model_validator(mode="after")
    def cohort(self):
        if any(not 0 <= threshold <= 100 for threshold in self.variant_snr_thresholds.values()):
            raise ValueError("Variant S/N thresholds must be between zero and one hundred")
        if self.mode in {"search", "benchmark"} and not self.targets:
            raise ValueError("Choose a frozen target roster")
        if self.split == "sealed" and not self.frozen_plan_sha256:
            raise ValueError("Freeze the search and scoring policy before opening sealed hosts")
        identities = [(t.host, t.period) for t in self.targets]
        if len(identities) != len(set(identities)):
            raise ValueError("Duplicate host/signal in target roster")
        return self
