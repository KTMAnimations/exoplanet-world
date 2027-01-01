from __future__ import annotations

from bisect import bisect_left
import csv
from glob import escape
import hashlib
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

from .archive_providers import MANIFESTS as ARCHIVE_MANIFESTS
from .inspector import prepare_observation
from .models import Artifact, ObservationMetadata, QualityMetrics, ReductionRequest, ReductionResult
from .executions import check_cancelled
from .storage import require_space
from .process_control import process_options, stop_process

CATALOG_ERROR_PREFIX = "NASA catalog lookup failed: "
EXOTIC_ERROR_PREFIX = "EXOTIC reduction failed: "


#exotic logs transit out of range
TRANSIT_OUTSIDE_FRAMES = "Error: Estimated mid-transit not in observation range"
NO_USABLE_FIT_MARK = "No usable light-curve fit remained"
TRANSIT_OUTSIDE_MESSAGE = ("EXOTIC's predicted mid-transit is outside these frames, so it could not fit a transit. "
                           "Check the planet, or correct its mid-transit time and period.")


def _transit_duration(root: Path) -> float | None:
    """full transit duration from fit values"""
    values = None
    try:
        initialization = json.loads((root / "inits.json").read_text())
        if initialization.get("exoplanet_world_parameter_source") == "observer":
            planet = initialization.get("planetary_parameters", {})
            values = [planet.get(name) for name in ("Orbital Period (days)", "Ratio of Distance to Stellar Radius (a/Rs)",
                                                    "Orbital Inclination (deg)", "Ratio of Planet to Stellar Radius (Rp/Rs)")]
        else:
            row = json.loads((root / "eaConf.json").read_text())[0]
            values = [row.get(name) for name in ("pl_orbper", "pl_ratdor", "pl_orbincl", "pl_ratror")]
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None
    try:
        period, distance, inclination, ratio = (float(value) for value in values)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) and value > 0 for value in (period, distance, inclination, ratio)):
        return None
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
    """no predicted transit overlaps the frames"""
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
    if failures and root is not None and NO_USABLE_FIT_MARK in failures[-1]:
        from .target_saturation import saturation_explanation
        explanation = saturation_explanation(root)
        if explanation:
            return EXOTIC_ERROR_PREFIX + explanation
    return failures[-1] if failures else None


class ExoticRunError(RuntimeError):
    """raised when exotic fails"""


class ReportAlignmentError(ValueError):
    """report contains unverified image positions"""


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
        and path.name not in {"microobservatory-source.json", "microobservatory.zip", *ARCHIVE_MANIFESTS}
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
            sha256=hashlib.sha256(path.read_bytes()).hexdigest() if path == main_report else None,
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
        #older reductions may name unaccepted filter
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


def _fit_places_transit(output: Path, midpoint: float | None, uncertainty: float | None) -> bool:
    """fitted midpoint lies inside light curve"""
    series = _native_output(output, "FinalLightCurve_*.csv", prefer_temp=True)
    if midpoint is None or uncertainty is None or series is None:
        return False
    try:
        times = [float(line.split(",")[0]) for line in series.read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.startswith("#")]
    except (OSError, ValueError):
        return False
    return len(times) > 1 and min(times) <= midpoint - 3 * uncertainty and midpoint + 3 * uncertainty <= max(times)


def quality_from_output(output: Path) -> QualityMetrics:
    outside = transit_outside_frames(output.parent / "exotic.log")
    metrics = QualityMetrics(transit_outside_frames=outside)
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
    #catalog papers can put prediction hours off
    outside = outside and not _fit_places_transit(output, *measurement("Mid-Transit Time (Tmid)"))
    return QualityMetrics(
        transit_outside_frames=outside,
        residual_scatter_percent=scatter if scatter is not None and math.isfinite(scatter) else None,
        comparison_star=comparison,
        transit_depth_percent=depth,
        transit_depth_uncertainty_percent=depth_uncertainty,
        radius_ratio=radius,
        radius_ratio_uncertainty=radius_uncertainty,
    )


def validate_report_alignment(output: Path, report: Path, rows) -> None:
    """check ordered report times against failed registrations"""
    suffix = report.name.removeprefix("AAVSO_").removesuffix(".txt")
    status = _native_output(output, f"PlateStatus_{escape(suffix)}.csv", prefer_temp=True)
    if status is None:
        return
    times = [row[0] for row in rows]
    failed = set()
    #exotic rounds bjd to eight decimals
    tolerance = 5.5e-9
    with status.open(encoding="utf-8-sig", newline="") as stream:
        for plate in csv.DictReader(stream):
            if (plate.get("alignment_error") or "").strip().lower() not in {"true", "1"}:
                continue
            try:
                bjd = float(plate.get("time") or "nan")
            except ValueError:
                bjd = math.nan
            if not math.isfinite(bjd) or bjd <= 0:
                raise ReportAlignmentError("A failed alignment lacks a valid exposure time. Reduce the original images again.")
            index = bisect_left(times, bjd - tolerance)
            if index < len(times) and abs(times[index] - bjd) <= tolerance:
                failed.add(index)
    if failed:
        count = len(failed)
        noun = "measurement" if count == 1 else "measurements"
        raise ReportAlignmentError(f"The report includes {count} {noun} from images that failed to align. "
                                   "Reduce the original images again before submitting.")


def _validate_exotic_output(output: Path, *, for_submission: bool = False, check_alignment: bool = True) -> None:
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
        if for_submission or check_alignment:
            validate_report_alignment(output, report, rows)
        protocol_path = output.parent / "sampling-protocol.json"
        protocol = json.loads(protocol_path.read_text()) if protocol_path.is_file() else {}
        if not isinstance(protocol, dict):
            raise ValueError("The saved fitting protocol is invalid.")
        profiled = protocol.get("version") == 3
        if for_submission and not profiled and len(rows) >= 3:
            from .airmass_headers import MINIMUM_SPAN_DAYS
            from .liverpool_metadata import is_rise
            setup_path = output.parent / "observing-setup.json"
            if (rows[-1][0] - rows[0][0] >= MINIMUM_SPAN_DAYS
                    and all(row[3] == rows[0][3] for row in rows)
                    and setup_path.is_file()
                    and is_rise(json.loads(setup_path.read_text()).get("liverpool", {}))):
                raise ValueError("The RISE report repeats one airmass throughout the sequence. Reduce the original frames again before submitting.")
        if profiled or for_submission:
            from .exotic_baseline import validate_export
            curve = _native_output(output, "FinalLightCurve_*.csv", prefer_temp=True)
            validate_export(curve, rows, profiled=profiled)
    except ReportAlignmentError as error:
        raise ExoticRunError(str(error)) from error
    except (OSError, ValueError, UnicodeError, SyntaxError, csv.Error) as error:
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
    lco_headers: dict[str, fits.Header] | None = None,
    raw_checks: dict[str, tuple[fits.Header | None, str | None]] | None = None,
) -> ObservationMetadata:
    data_root = Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", "/data")).resolve()
    work_root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve()
    archive = _safe_child(data_root, request.archive_path)
    job_path = _safe_child(work_root, request.job_id)
    if (job_path / "microobservatory-source.json").is_file():
        archive = job_path / "microobservatory.zip"
    else:
        from .archive_providers import import_archive
        archive = import_archive(job_path) or archive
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
        lco_headers=lco_headers,
        raw_checks=raw_checks,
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
    """keep attempt diagnostics before running state"""
    previous = job_path / "previous-attempts" / str(time.time_ns())
    for name in ("exotic.log", "science-preparation.log", "quick-look.json", "quick-look.json.tmp", "quick-look.registration.json", "quick-look.registration.json.tmp", "fit-trials.json", "fit-trials.json.tmp", "photometry-progress.json", "photometry-progress.json.tmp"):
        path = job_path / name
        if path.exists():
            previous.mkdir(parents=True, exist_ok=True)
            path.rename(previous / name)


def reduction_timeout(frame_count: int, *, refit: bool = False) -> int:
    configured = os.environ.get("EXOPLANET_WORLD_JOB_TIMEOUT")
    if configured is not None:
        return int(configured)  #keep operator time limit
    if refit:
        return 7200
    #time limit scales with frame count
    return max(7200, 1800 + 30 * min(10_000, max(0, frame_count)))


def run_reduction(request: ReductionRequest, progress: ProgressCallback, cancelled: Event | None = None) -> ReductionResult:
    check_cancelled(cancelled)
    work_root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")).resolve()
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
    """run pinned cli then validate output"""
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
