"""Validate immutable science settings separately from trusted local file inputs."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import RampPolicy
from .models import identifier

UTC = dt.timezone.utc
DATA = Path(__file__).with_name("data")
VERSION = "roman-1"
UTC_PATTERN = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?(?:Z|\+00:00)"
)
RUN_NAMES = {
    "archive": "Roman WFI",
    "commissioning": "Commissioning field 3",
    "upload": "Imported photometry",
    "demo": "Simulated events",
    "benchmark": "Injection and recovery",
}


def utc_string(value: dt.datetime | None = None) -> str:
    return (
        (value or dt.datetime.now(UTC))
        .astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def utc_time(value: str) -> dt.datetime:
    if not UTC_PATTERN.fullmatch(value):
        raise ValueError("Use UTC timestamps with an explicit Z suffix.")
    return dt.datetime.fromisoformat(value)


class Settings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    )

    mode: Literal["archive", "commissioning", "upload", "demo", "benchmark"]
    name: str = Field(default="", max_length=80)
    search: Literal["both", "transit", "lensing"] = "both"
    product: Literal["catalog", "image"] = "catalog"
    ramp_policy: RampPolicy = "strict"
    program: int = Field(default=1420, ge=1, le=99999)
    detector: str = Field(default="WFI06", pattern=r"^WFI(0[1-9]|1[0-8])$")
    band: Literal["F062", "F087", "F106", "F129", "F146", "F158", "F184", "F213"] = (
        "F146"
    )
    start_utc: str | None = Field(default=None, max_length=40)
    end_utc: str | None = Field(default=None, max_length=40)
    ra_deg: float | None = Field(default=None, ge=0, lt=360)
    dec_deg: float | None = Field(default=None, ge=-90, le=90)
    visits: list[str] = Field(default_factory=list, max_length=1000)
    datasets: list[str] | None = Field(default=None, min_length=1, max_length=200)
    max_exposures: int = Field(default=120, ge=1, le=100000)
    max_sources: int = Field(default=100, ge=1, le=1000000)
    min_period_days: float = Field(default=0.5, ge=0.1, le=10000)
    max_period_days: float = Field(default=10.0, ge=0.1, le=10000)
    min_snr: float = Field(default=7.0, ge=3, le=1000)
    light_curve_csv: str | None = None
    sources_csv: str | None = None
    watch: bool = False
    catalog_checks: bool = False
    seed: int = Field(default=1420, ge=0, le=2147483647)
    trials: int = Field(default=12, ge=1, le=100000)
    include_pixels: bool = False


class LocalFiles(BaseModel):
    """Never accepted by the service, even within a nested configuration."""

    model_config = Settings.model_config
    curves: str | None = None
    mapping: dict[str, str] = Field(default_factory=dict)
    defaults: dict = Field(default_factory=dict)
    sources: str | None = None
    psf: str | None = None
    snapshots: list[str] = Field(default_factory=list)
    images: list[str] = Field(default_factory=list)
    manifest: str | None = None
    cache: str | None = None
    offline: bool = False
    transit: dict = Field(default_factory=dict)
    lensing: dict = Field(default_factory=dict)
    workers: int = Field(default=1, ge=1, le=32)


def valid_csv(value: str, count: int) -> str:
    if not value.strip() or "\0" in value or len(value.encode("utf-8")) > count:
        raise ValueError("Expected non-empty UTF-8 CSV within the size limit.")
    return value


def _file(name: str) -> str:
    path = Path(name).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"Expected a regular file ({name}).")
    return str(path)


def parse(
    config: dict, local: dict | None, *, hosted: bool
) -> tuple[dict, dict, dict[str, str], str]:
    """Return public configuration, local-only options, private inputs and data class."""
    if hosted and local is not None:
        raise ValueError("File paths are only available to the local command line.")
    try:
        req = Settings.model_validate(config)
        files = LocalFiles.model_validate(local if local is not None else {})
    except ValidationError as exc:
        issue = exc.errors(include_input=False, include_context=False)[0]
        field = ".".join(map(str, issue["loc"]))[:64]
        raise ValueError(f"Invalid {field or 'request'}. {issue['msg']}") from None
    mode = req.mode
    if req.datasets is not None:
        from .archive import dataset_visits

        if (
            mode != "archive"
            or req.start_utc
            or req.end_utc
            or files.images
            or files.manifest
        ):
            raise ValueError(
                "Use exact detector exposure IDs only for an archive selection without UTC dates or other inputs."
            )
        req.visits = dataset_visits(
            req.program, req.detector, req.band, req.datasets, req.visits
        )
        if "max_exposures" not in config:
            req.max_exposures = len(req.datasets)
    archive = mode in {"archive", "commissioning"}
    if req.name.strip():
        identifier(req.name, "run name", 80)
    req.name = req.name.strip() or RUN_NAMES[mode]
    if req.min_period_days >= req.max_period_days:
        raise ValueError("The maximum trial period must exceed the minimum.")
    if (req.ra_deg is None) != (req.dec_deg is None):
        raise ValueError("Specify both sky coordinates in degrees.")
    if "max_exposures" not in config and mode == "commissioning":
        req.max_exposures = 37
    if "max_sources" not in config and mode in {"commissioning", "upload", "benchmark"}:
        req.max_sources = 1000
    if not archive and (
        req.sources_csv is not None
        or files.sources
        or files.images
        or files.manifest
        or files.psf
    ):
        raise ValueError(
            "A source list, WFI images, PSF or product manifest requires archive or commissioning mode."
        )
    if (
        files.curves
        and req.light_curve_csv is not None
        or files.sources
        and req.sources_csv is not None
    ):
        raise ValueError("Use only one input file per data type.")
    if mode == "upload" and req.light_curve_csv is None and not files.curves:
        raise ValueError("Upload requires a light curve file.")
    if (files.curves or req.light_curve_csv is not None) and mode not in {
        "upload",
        "benchmark",
    }:
        raise ValueError("Use upload or benchmark mode for light curves.")
    if mode == "commissioning" and any(
        k in config and config[k] != v
        for k, v in {"program": 1054, "detector": "WFI06", "band": "F146"}.items()
    ):
        raise ValueError("Commissioning mode is fixed to PID 1054, WFI06 and F146.")
    if (files.manifest or files.images) and req.ra_deg is not None:
        raise ValueError("Sky pointing filters require a live archive query.")
    if files.manifest:
        from .files import read
        from .archive import Product

        manifest = read(Path(_file(files.manifest)))
        rows = manifest.get("products") if isinstance(manifest, dict) else manifest
        if not isinstance(rows, list) or not rows:
            raise ValueError("A manifest needs at least one product.")
        product = Product.from_dict(rows[0])
        for k, v in (
            ("program", product.program),
            ("detector", product.detector),
            ("band", product.band),
            ("product", product.kind),
        ):
            if k not in config and (mode != "commissioning" or k == "product"):
                setattr(req, k, v)
            elif k != "program" or mode != "commissioning":
                if getattr(req, k) != v:
                    raise ValueError(f"Manifest conflicts with {k}.")
        if "max_exposures" not in config:
            req.max_exposures = min(100000, len(rows))
    if req.product == "image" and "ramp_policy" not in config:
        req.ramp_policy = "recovered"
    if "ramp_policy" in config and (not archive or req.product != "image"):
        raise ValueError("Pixel ramp handling is only available for image analysis.")
    if files.psf and req.product != "image":
        raise ValueError("A PSF requires image photometry.")
    if files.images and (files.manifest or req.product != "image" or mode != "archive"):
        raise ValueError(
            "Local images require archive mode with the image product and no MAST manifest."
        )
    if files.offline and archive and not (files.images or files.manifest):
        raise ValueError(
            "Offline archive runs need a product manifest or local images."
        )
    if files.images and "max_exposures" not in config:
        req.max_exposures = min(100000, len(files.images))
    if files.images and len(files.images) > req.max_exposures:
        raise ValueError("The number of local images exceeds the exposure limit.")
    if hosted:
        if req.program not in (1420, 1018, 1054):
            raise ValueError("Choose a supported Roman program.")
        if req.max_sources > 1000 or req.max_exposures > (
            200 if req.product == "image" else 2000
        ):
            raise ValueError("Reduce the source or exposure count for a hosted search.")
        if len(req.visits) > 100 or not 6 <= req.trials <= 48:
            raise ValueError("Use up to 100 visits or 6 to 48 benchmark trials.")
        if not (
            0.2 <= req.min_period_days < req.max_period_days <= 60
            and 5 <= req.min_snr <= 50
        ):
            raise ValueError(
                "Use a period range within 0.2 to 60 days and a minimum S/N between 5 and 50."
            )
    if bool(req.start_utc) != bool(req.end_utc):
        raise ValueError("Both start and end UTC timestamps are required.")
    windows = sum(
        bool(x) for x in (req.visits, req.start_utc, files.images, files.manifest)
    )
    if mode == "archive" and windows != 1:
        raise ValueError(
            "Choose one archive input, either UTC dates, visit IDs, a local manifest or local files."
        )
    if mode != "archive" and (req.visits or req.start_utc or req.ra_deg is not None):
        raise ValueError(
            "Only archive runs can override the visit, date or sky selection."
        )
    if req.visits:
        if any(
            not re.fullmatch(r"[0-9]{19}", v) or not v.startswith(f"{req.program:05d}")
            for v in req.visits
        ):
            raise ValueError(
                "Visit IDs must be 19 digits starting with the five-digit program."
            )
        req.visits = list(dict.fromkeys(req.visits))
    if req.start_utc:
        start, end = utc_time(req.start_utc), utc_time(req.end_utc)
        if start < dt.datetime(2026, 8, 30, tzinfo=UTC) or end > dt.datetime(
            2100, 1, 1, tzinfo=UTC
        ):
            raise ValueError("Select a UTC window after Roman launch and before 2100.")
        if (
            not dt.timedelta(seconds=1)
            <= end - start
            <= dt.timedelta(days=14 if hosted else 366)
        ):
            raise ValueError(
                "The UTC interval must be positive and within the search window limit."
            )
        req.start_utc, req.end_utc = utc_string(start), utc_string(end)
    if req.watch and (mode != "archive" or req.program != 1420 or not req.start_utc):
        raise ValueError("Watching requires a dated Galactic Bulge Survey search.")
    if mode == "commissioning":
        req.program, req.detector, req.band = 1054, "WFI06", "F146"
    uploads = {}
    if req.light_curve_csv is not None:
        uploads["curves.csv"] = valid_csv(req.light_curve_csv, 8 * 1024**2)
    if req.sources_csv is not None:
        uploads["sources.csv"] = valid_csv(req.sources_csv, 256 * 1024)
    options = files.model_dump(exclude_none=True)
    for name in ("curves", "sources", "psf", "manifest"):
        if name in options:
            options[name] = _file(options[name])
    for name in ("snapshots", "images"):
        options[name] = [_file(f) for f in options[name]]
    if files.cache is not None:
        options["cache"] = str(Path(files.cache).expanduser().resolve())
    public = req.model_dump(
        exclude={"light_curve_csv", "sources_csv"}, exclude_none=True
    )
    if not archive or req.product != "image":
        public.pop("ramp_policy", None)
    if files.images:
        # Imported frames carry their own filter, detector and program.
        # Never advertise the form defaults as verified archive metadata.
        for k in ("program", "detector", "band", "visits"):
            public.pop(k, None)
    if not archive:
        for k in ("program", "detector", "band", "product", "visits", "max_exposures"):
            public.pop(k, None)
    if mode not in {"demo", "benchmark"}:
        public.pop("seed")
    if mode != "benchmark":
        public.pop("trials")
        public.pop("include_pixels")
    if mode in {"demo", "benchmark"}:
        kind = "synthetic"
    elif not archive or files.images:
        kind = "imported"
    elif req.program in {1054, 1018}:
        kind = "commissioning"
    else:
        kind = "science"
    return public, options if not hosted else {}, uploads, kind
