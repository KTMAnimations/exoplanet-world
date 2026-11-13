from __future__ import annotations

import os
import json
import re
import subprocess
import sys
import time
import zipfile
import math
from pathlib import Path
from threading import Event
from typing import Callable

from astropy.io import fits
from PIL import Image

from .inspector import prepare_observation
from .models import Artifact, ObservationMetadata, PriorLimit, QualityMetrics, ReductionRequest, ReductionResult
from .executions import check_cancelled
from .storage import require_space
from .process_control import process_options, stop_process

CATALOG_ERROR_PREFIX = "NASA catalog lookup failed: "
EXOTIC_ERROR_PREFIX = "EXOTIC reduction failed: "


# EXOTIC 4.3.1 logs this when no predicted mid-transit falls inside the frames,
# then still runs its fit. Whatever stops that fit, this is the reason to show.
TRANSIT_OUTSIDE_FRAMES = "Error: Estimated mid-transit not in observation range"
TRANSIT_OUTSIDE_MESSAGE = ("EXOTIC's predicted mid-transit is outside these frames, so it could not fit a transit. "
                           "Check the planet, or correct its mid-transit time and period.")


def _number(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _fit_priors(root: Path) -> dict[str, float | None]:
    """The planet values EXOTIC fits with: the observer's parameters when
    supplied, otherwise its saved NASA selection (uncertainties as EXOTIC
    combines the archive's upper and lower errors)."""
    try:
        initialization = json.loads((root / "inits.json").read_text())
        if initialization.get("exoplanet_world_parameter_source") == "observer":
            planet = initialization.get("planetary_parameters", {})
            return {key: _number(planet.get(name)) for key, name in (
                ("per", "Orbital Period (days)"), ("per_unc", "Orbital Period Uncertainty"),
                ("tmid", "Published Mid-Transit Time (BJD-UTC)"), ("tmid_unc", "Mid-Transit Time Uncertainty"),
                ("ars", "Ratio of Distance to Stellar Radius (a/Rs)"), ("inc", "Orbital Inclination (deg)"),
                ("rprs", "Ratio of Planet to Stellar Radius (Rp/Rs)"))}
        row = json.loads((root / "eaConf.json").read_text())[0]

        def spread(name: str) -> float | None:
            upper, lower = _number(row.get(name + "err1")), _number(row.get(name + "err2"))
            return math.sqrt(abs(upper * lower)) if upper is not None and lower is not None else None
        return {"per": _number(row.get("pl_orbper")), "per_unc": spread("pl_orbper"),
                "tmid": _number(row.get("pl_tranmid")), "tmid_unc": spread("pl_tranmid"),
                "ars": _number(row.get("pl_ratdor")), "inc": _number(row.get("pl_orbincl")),
                "rprs": _number(row.get("pl_ratror"))}
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return {}


def _transit_duration(root: Path) -> float | None:
    """EXOTIC's planet's full transit duration (days), from the values it fits with."""
    priors = _fit_priors(root)
    values = [priors.get(name) for name in ("per", "ars", "inc", "rprs")]
    if not all(value is not None and value > 0 for value in values):
        return None
    period, distance, inclination, ratio = values  # type: ignore[misc]
    impact = distance * math.cos(math.radians(inclination))
    chord = (1 + ratio) ** 2 - impact ** 2
    sine = distance * math.sin(math.radians(inclination))
    if chord <= 0 or sine <= 0:
        return None
    return period / math.pi * math.asin(min(1.0, math.sqrt(chord) / sine))


def _logged_value(output: str, key: str) -> float | None:
    found = re.findall(rf"^\s*{key}:([-+0-9.eE]+)\s*$", output, re.M)
    try:
        value = float(found[-1]) if found else None
    except ValueError:
        return None
    return value if value is not None and math.isfinite(value) else None


def transit_missed_frames(output: str, root: Path | None = None) -> bool:
    """EXOTIC found no predicted midpoint in the frames, and no part of the
    predicted transit it fits around overlaps them. A partial transit whose
    midpoint lies just outside the frames is not a miss."""
    if TRANSIT_OUTSIDE_FRAMES not in output:
        return False
    start, end, prior = (_logged_value(output, key) for key in ("start", "end", "prior"))
    duration = _transit_duration(root) if root is not None else None
    if None in (start, end, prior) or duration is None:
        return True
    return prior + duration / 2 < start or prior - duration / 2 > end


def exotic_failure_message(output: str, root: Path | None = None) -> str | None:
    failures = [line for line in output.splitlines()
                if line.startswith((CATALOG_ERROR_PREFIX, EXOTIC_ERROR_PREFIX))]
    if failures and failures[-1].startswith(EXOTIC_ERROR_PREFIX) and transit_missed_frames(output, root):
        return EXOTIC_ERROR_PREFIX + TRANSIT_OUTSIDE_MESSAGE
    return failures[-1] if failures else None


class ExoticRunError(RuntimeError):
    """Raised when EXOTIC does not finish successfully."""


ProgressCallback = Callable[[int, str, ObservationMetadata | None], None]


def _safe_child(root: Path, relative: str) -> Path:
    root = root.resolve()
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        raise ExoticRunError("Requested path is outside the configured root.")
    return candidate


def _kind(path: Path) -> str:
    name = path.name.lower()
    if name == "submission.zip":
        return "package"
    if "finallightcurve" in name and name.endswith(".png"):
        return "plot"
    if name.startswith("aavso_") and name.endswith(".txt"):
        return "report"
    if "fov_" in name and name.endswith(".png"):
        return "image"
    if name.endswith(".log"):
        return "log"
    return "other"


def _artifacts(job_path: Path) -> list[Artifact]:
    main_plot = _native_output(job_path / "output", "FinalLightCurve_*.png")
    main_report = _native_output(job_path / "output", "AAVSO_*.txt")
    paths = [
        path
        for path in job_path.rglob("*")
        if path.is_file() and not {"dataset", "science-input", "calibration-input", "previews", "previous-attempts", "preview-calibration", "reference-wcs", "filter-refits"}.intersection(path.relative_to(job_path).parts)
        and not path.name.startswith((".results-", ".restore-"))
        and not path.name.startswith("frame-preparation.")
        and not path.name.startswith("quick-look.")
        and not path.name.startswith("fit-trials.")
        and not path.name.startswith("photometry-progress.")
        and path.name not in {"microobservatory-source.json", "microobservatory.zip", "liverpool-source.json"}
        and not path.name.startswith("plate-solve-")
        and not path.name.startswith("input-restore-")
        and path.name not in {"input-retention.json", "input-provenance.json", "results.zip", "results-storage.json"}
        and path.name not in {"plate-solve.json", "planet-identity.json", "nasa-parameters.json", "reference-chart.json", "reference-wcs.fits", "observation-review.json", "frame-exclusions.json", "reduction-selection.json", "report-review.json", "color-review.json", "refit-input.txt", "sequence-screening.json", "frame-checks.json", "frame-preparation.json", "photometry-review.json", ".cache-access"}
    ]
    from .result_storage import archived_outputs
    paths.extend(archived_outputs(job_path / "output", "*"))
    priority = {"plot": 0, "report": 1, "image": 2, "package": 3, "other": 4, "log": 5}
    result = [
        Artifact(
            path=path.relative_to(job_path).as_posix(),
            name=path.name,
            kind="other" if (_kind(path) == "plot" and path != main_plot) or (_kind(path) == "report" and path != main_report) else _kind(path),
            size=path.stat().st_size,
        )
        for path in paths
    ]
    return sorted(result, key=lambda item: (priority.get(item.kind, 9), item.name))


def _native_output(output: Path, pattern: str, *, prefer_temp: bool = False) -> Path | None:
    from .result_storage import archived_outputs
    saved = archived_outputs(output, pattern)
    candidates = [path for path in (saved or output.rglob(pattern)) if path.is_file()
                  and not any(part.lower() in {"diagnostics", "variables"} or re.fullmatch(r"comp\d+", part, re.I)
                              for part in path.relative_to(output).parts[:-1])
                  and "highres" not in path.name.lower()]
    def rank(path: Path):
        relative = path.relative_to(output)
        folder = relative.parts[0] if len(relative.parts) > 1 else ""
        priority = 0 if prefer_temp and folder == "temp" else 1 if folder in {"", "AAVSO_Files"} else 2
        return priority, relative.as_posix()
    return min(candidates, key=rank) if candidates else None


def _create_submission_package(output: Path) -> None:
    from .result_storage import restore_results
    restore_results(output.parent)
    report = _native_output(output, "AAVSO_*.txt")
    plot = _native_output(output, "FinalLightCurve_*.png")
    fov = _native_output(output, "FOV_*LinearStretch*.png")
    if report is None or plot is None:
        return
    package = output.parent / "submission.zip"
    temporary = package.with_suffix(".zip.partial")
    from .lco_package import supplemental_files, manifest
    extra = supplemental_files(output.parent)
    optional, missing = [], []
    if extra:
        if fov is None:
            missing.append("FOV_*LinearStretch*.png")
        for pattern in ("FinalParams_*.json", "FinalLightCurve_*.csv", "FinalLightCurve_*.pdf", "Triangle_*.png"):
            file = _native_output(output, pattern, prefer_temp=pattern.startswith("FinalParams"))
            if file is None:
                missing.append(pattern)
            else:
                optional.append(file)
        provider = json.loads(extra["observing-setup.json"])["instrument"]
        for name in (f"{provider}-provenance.json", "selection.json"):
            if name not in extra:
                missing.append(name)
    try:
        from .aavso_filters import compatible_report
        # Earlier reductions may name a filter Exosite cannot accept; package its accepted form.
        report_bytes = compatible_report(report.read_bytes().decode("utf-8-sig")).encode()
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            files = [plot, *([fov] if fov is not None else []), *optional]
            bundle.writestr(report.name, report_bytes)
            for file in files:
                bundle.write(file, file.name)
            if extra:
                for name, data in extra.items():
                    bundle.writestr(name, data)
                contents = {report.name: report_bytes, **{file.name: file.read_bytes() for file in files}, **extra}
                bundle.writestr("manifest.json", json.dumps(manifest(contents, optional_missing=missing), indent=2))
        temporary.replace(package)
    finally:
        temporary.unlink(missing_ok=True)


def transit_outside_frames(log: Path) -> bool:
    try:
        output = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return transit_missed_frames(output, log.parent)


def _report_values(report: Path | None, key: str) -> dict:
    """EXOTIC's #PRIORS-XC or #RESULTS-XC record from its AAVSO report."""
    try:
        with report.open(encoding="utf-8", errors="replace") as stream:  # type: ignore[union-attr]
            for line in stream:
                if line.startswith(f"#{key}-XC="):
                    values = json.loads(line.split("=", 1)[1])
                    return values if isinstance(values, dict) else {}
                if not line.startswith("#"):
                    break
    except (AttributeError, OSError, ValueError):
        pass
    return {}


def _reported(values: dict, name: str) -> tuple[float | None, float | None]:
    entry = values.get(name)
    if not isinstance(entry, dict):
        return None, None
    uncertainty = _number(entry.get("uncertainty"))
    return _number(entry.get("value")), uncertainty if uncertainty is not None and uncertainty > 0 else None


def prior_limits(output: Path) -> list[PriorLimit]:
    """Fitted values within one posterior standard deviation of a bound of
    EXOTIC 4.3.1's final fit: Rp/Rs in [0, 1.25 x prior]; inclination within
    5 degrees of the prior (90 degrees is geometry, not a prior); mid-transit
    time within 35 sigma of the propagated ephemeris, clipped to a quarter
    period. The posterior there is cut off by the bound, not by the data."""
    report = _native_output(output, "AAVSO_*.txt")
    results, priors = _report_values(report, "RESULTS"), _report_values(report, "PRIORS")
    source = _fit_priors(output.parent)
    limits: list[PriorLimit] = []

    def prior(name: str, key: str) -> float | None:
        # The report holds EXOTIC's own prior, rounded to its uncertainty.
        value, uncertainty = _reported(priors, name)
        return value if value is not None and uncertainty is not None else source.get(key)

    def check(parameter: str, fitted: tuple[float | None, float | None], *bounds: float | None) -> None:
        value, sigma = fitted
        if value is None or sigma is None:
            return
        near = [bound for bound in bounds if bound is not None and abs(value - bound) <= sigma]
        if near:
            limits.append(PriorLimit(parameter=parameter, limit=min(near, key=lambda bound: abs(value - bound))))

    rprs = prior("Rp/R*", "rprs")
    if rprs is not None and rprs > 0:
        check("rprs", _reported(results, "Rp/R*"), 0.0, 1.25 * rprs)
    tmid = _reported(results, "Tc")
    period, period_unc, epoch_mid, mid_unc = (source.get(key) for key in ("per", "per_unc", "tmid", "tmid_unc"))
    if tmid[0] is not None and period and period > 0 and None not in (period_unc, epoch_mid, mid_unc):
        epoch = round((tmid[0] - epoch_mid) / period)
        predicted = epoch_mid + epoch * period
        lower = max(epoch_mid - 35 * mid_unc + epoch * (period - 35 * period_unc), predicted - period / 4)
        upper = min(epoch_mid + 35 * mid_unc + epoch * (period + 35 * period_unc), predicted + period / 4)
        check("tmid", tmid, lower, upper)
    inc = prior("inc", "inc")
    if inc is not None:
        check("inc", _reported(results, "inc"), inc - 5, inc + 5 if inc + 5 < 90 else None)
    return limits


def quality_from_output(output: Path) -> QualityMetrics:
    outside = transit_outside_frames(output.parent / "exotic.log")
    limits = prior_limits(output)
    metrics = QualityMetrics(transit_outside_frames=outside, prior_limits=limits)
    parameters = _native_output(output, "FinalParams_*.json", prefer_temp=True)
    if parameters is None:
        return metrics
    try:
        payload = json.loads(parameters.read_text(encoding="utf-8"))
        values = payload.get("FINAL PLANETARY PARAMETERS", {})
    except (OSError, ValueError, AttributeError):
        return metrics

    def measurement(label: str) -> tuple[float | None, float | None]:
        raw = str(values.get(label, ""))
        number = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
        match = re.search(rf"({number})\s*(?:\+/-|±)\s*({number})", raw)
        parsed = (float(match.group(1)), float(match.group(2))) if match else (None, None)
        return parsed if all(value is not None and math.isfinite(value) for value in parsed) else (None, None)

    scatter_match = re.search(
        r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
        str(values.get("Scatter in the residuals of the lightcurve fit is", values.get("Scatter in the residuals", ""))),
    )
    depth, depth_uncertainty = measurement("Transit depth (Rp/Rs)^2")
    radius, radius_uncertainty = measurement("Ratio of Planet to Stellar Radius (Rp/R*)")
    comparison = str(values.get("Best Comparison Star", "")).strip() or None
    scatter = float(scatter_match.group(1)) if scatter_match else None
    return QualityMetrics(
        transit_outside_frames=outside,
        prior_limits=limits,
        residual_scatter_percent=scatter if scatter is not None and math.isfinite(scatter) else None,
        comparison_star=comparison,
        transit_depth_percent=depth,
        transit_depth_uncertainty_percent=depth_uncertainty,
        radius_ratio=radius,
        radius_ratio_uncertainty=radius_uncertainty,
    )


def _validate_exotic_output(output: Path) -> None:
    from .result_storage import restore_results
    restore_results(output.parent)
    report = _native_output(output, "AAVSO_*.txt")
    plot = _native_output(output, "FinalLightCurve_*.png")
    if report is None or plot is None:
        raise ExoticRunError("EXOTIC finished without a complete report and light-curve plot.")
    try:
        with Image.open(plot) as image:
            if image.format != "PNG":
                raise ValueError("The light-curve image is not a PNG.")
            image.verify()
        headers = {}
        rows = []
        for line in report.read_text(encoding="utf-8").splitlines():
            if line.startswith("#"):
                key, separator, value = line[1:].partition("=")
                if separator:
                    headers[key] = value
            elif line.strip():
                values = [float(value) for value in line.split(",")]
                if len(values) not in (4, 5) or not all(math.isfinite(value) for value in values) or min(values[:4]) <= 0:
                    raise ValueError("The report contains incomplete or nonfinite measurements.")
                rows.append(values)
        if (headers.get("TYPE") != "EXOPLANET" or headers.get("DATE_TYPE") != "BJD_TDB"
                or headers.get("MEASUREMENT_TYPE") != "Rnflux" or len(rows) < 2
                or any(second[0] <= first[0] for first, second in zip(rows, rows[1:]))):
            raise ValueError("The report lacks complete, ordered BJD_TDB measurements.")
    except (OSError, ValueError, UnicodeError, SyntaxError) as error:
        raise ExoticRunError(f"EXOTIC produced incomplete output: {error} The original observation is retained for retry.") from error


def _remove_corrupt_reference_files(cache_root: Path | None = None) -> int:
    root = cache_root or Path(os.environ.get("LDTK_ROOT") or Path.home() / ".ldtk")
    removed = 0
    for path in root.rglob("*.fits") if root.is_dir() else []:
        try:
            fits.getheader(path)
        except (OSError, ValueError):
            try:
                path.unlink()
                removed += 1
            except OSError:
                continue
    return removed


def inspect_observation(
    request: ReductionRequest, *, build_initialization: bool = False, cancelled: Event | None = None,
    inspection_progress: Callable[[float, str], None] | None = None,
) -> ObservationMetadata:
    data_root = Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", os.environ.get("EXORELAY_DATA_ROOT", "/data"))).resolve()
    work_root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work"))).resolve()
    archive = _safe_child(data_root, request.archive_path)
    job_path = _safe_child(work_root, request.job_id)
    if (job_path / "microobservatory-source.json").is_file():
        archive = job_path / "microobservatory.zip"
    elif (job_path / "liverpool-source.json").is_file():
        archive = job_path / "dataset/liverpool-provenance.json"
    elif (job_path / "lco-source.json").is_file():
        archive = job_path / "lco.zip" if (job_path / "lco.zip").is_file() else job_path / "dataset" / "lco-provenance.json"
    dataset = job_path / "dataset"
    output = job_path / "output"
    job_path.mkdir(parents=True, exist_ok=True)
    if not archive.is_file():
        raise ExoticRunError("The observation archive does not exist. Retry this import or upload.")
    if archive.suffix == ".txt":
        from .report_refit import inspect_report, prepare_refit
        from .models import RefitSettings
        if build_initialization:
            if request.refit is None:
                raise ValueError("Review the report's refit settings before starting EXOTIC")
            return prepare_refit(archive, job_path, request.observer_code, RefitSettings.model_validate(request.refit))
        review = inspect_report(archive, job_path)
        return ObservationMetadata(target=review["planet_name"], telescope="Report refit", observed_at=review["observed_at"], frame_count=review["points"], initialization_path=str(job_path / "inits.json"))
    return prepare_observation(
        archive=archive,
        dataset=dataset,
        output=output,
        observer_code=request.observer_code,
        build_initialization=build_initialization,
        selection=request.selection,
        cancelled=cancelled,
        inspection_progress=inspection_progress,
    )


def wait_for_process(process: subprocess.Popen, timeout: float, cancelled: Event | None = None, *, storage_path: Path | None = None, tick=None) -> int:
    deadline = time.monotonic() + timeout
    next_storage_check = 0.0
    try:
        while True:
            check_cancelled(cancelled)
            if tick is not None:
                tick()
            if storage_path is not None and time.monotonic() >= next_storage_check:
                require_space(storage_path)
                next_storage_check = time.monotonic() + 5
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            try:
                return process.wait(timeout=min(0.25, remaining))
            except subprocess.TimeoutExpired:
                continue
    except BaseException:
        stop_process(process)
        raise


def archive_reduction_log(job_path: Path) -> None:
    """Retain attempt diagnostics before the new running state can read them."""
    previous = job_path / "previous-attempts" / str(time.time_ns())
    for name in ("exotic.log", "science-preparation.log", "quick-look.json", "quick-look.json.tmp", "fit-trials.json", "fit-trials.json.tmp", "photometry-progress.json", "photometry-progress.json.tmp"):
        path = job_path / name
        if path.exists():
            previous.mkdir(parents=True, exist_ok=True)
            path.rename(previous / name)


def reduction_timeout(frame_count: int, *, refit: bool = False) -> int:
    configured = os.environ.get("EXOPLANET_WORLD_JOB_TIMEOUT", os.environ.get("EXORELAY_JOB_TIMEOUT"))
    if configured is not None:
        return int(configured)  # Preserve an operator's explicit time limit.
    if refit:
        return 7200
    # Full-resolution archival nights take much longer than small MObs runs:
    # allow 30 seconds per frame plus 30 minutes for setup/fitting. The former
    # six-hour ceiling could kill a healthy 1,689-frame run before it finished.
    # Bound the estimate at the supported 10,000-frame input limit instead;
    # cancellation and free-space checks remain active throughout.
    return max(7200, 1800 + 30 * min(10_000, max(0, frame_count)))


def run_reduction(request: ReductionRequest, progress: ProgressCallback, cancelled: Event | None = None) -> ReductionResult:
    check_cancelled(cancelled)
    work_root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work"))).resolve()
    job_path = _safe_child(work_root, request.job_id)
    from .result_storage import restore_results
    restore_results(job_path)
    output = job_path / "output"
    if output.exists():
        previous = job_path / "previous-attempts" / str(time.time_ns())
        previous.mkdir(parents=True)
        output.rename(previous / "output")
    is_refit = request.archive_path.endswith(".txt")
    progress(6, "Checking EXOTIC report" if is_refit else "Checking observation", None)
    from .exotic_reduction import prepare
    metadata = prepare(request, cancelled=cancelled,
                                   inspection_progress=lambda _fraction, message: progress(19, message, None))
    check_cancelled(cancelled)
    progress(16, f"Detected {metadata.target} in {metadata.frame_count} {'measurements' if is_refit else 'science frames'}", metadata)
    return run_initialized(job_path, metadata, is_refit, progress, cancelled)


def run_initialized(job_path: Path, metadata: ObservationMetadata, is_refit: bool,
                    progress: ProgressCallback, cancelled: Event | None = None, *, log_path: Path | None = None) -> ReductionResult:
    """Run the pinned CLI on a prepared initialization, then validate its output."""
    output = job_path / "output"
    log_path = log_path or job_path / "exotic.log"
    progress(20, "Loading EXOTIC 4.3.1", None)
    output_text = ""
    from .planet_parameters import catalog_mode
    parameter_mode = catalog_mode(metadata.initialization_path, refit=is_refit)
    for attempt in range(2):
        check_cancelled(cancelled)
        with log_path.open("a" if attempt else "w", encoding="utf-8", buffering=1) as log:
            if attempt:
                log.write("\nRetrying EXOTIC after clearing corrupt reference files.\n")
            process = subprocess.Popen(
                [sys.executable, str(Path(__file__).with_name("exotic_process.py")), "-pre" if is_refit else "-red", metadata.initialization_path, parameter_mode],
                cwd=job_path,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                **process_options(),
                env={
                    **os.environ,
                    "MPLBACKEND": "Agg",
                    "EXOPLANET_WORLD_JOB_ROOT": str(job_path),
                    "PYTHONUNBUFFERED": "1",
                },
            )
            try:
                return_code = wait_for_process(process, reduction_timeout(metadata.frame_count, refit=is_refit), cancelled, storage_path=job_path)
            except subprocess.TimeoutExpired as exc:
                log.write("\nEXOTIC exceeded the configured run time limit.\n")
                raise ExoticRunError("EXOTIC exceeded the configured run time limit.") from exc
        output_text = log_path.read_text(encoding="utf-8", errors="replace")
        check_cancelled(cancelled)
        if return_code == 0:
            break
        if attempt == 0 and "Empty or corrupt FITS file" in output_text:
            removed = _remove_corrupt_reference_files()
            if removed:
                progress(20, f"Retrying EXOTIC after refreshing {removed} reference files", None)
                continue
        failure = exotic_failure_message(output_text, job_path)
        if failure:
            raise ExoticRunError(failure)
        tail = "\n".join(output_text.splitlines()[-8:])
        raise ExoticRunError(f"EXOTIC exited with code {return_code}. {tail}".strip())

    progress(94, "Collecting EXOTIC output", None)
    check_cancelled(cancelled)
    _validate_exotic_output(output)
    progress(96, "Packaging EXOTIC results", None)
    _create_submission_package(output)
    check_cancelled(cancelled)
    return ReductionResult(
        metadata=metadata,
        artifacts=_artifacts(job_path),
        quality=quality_from_output(output),
    )
