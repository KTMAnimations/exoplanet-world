from __future__ import annotations

import os
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Callable

from .inspector import prepare_observation
from .models import Artifact, ObservationMetadata, QualityMetrics, ReductionRequest, ReductionResult


class ExoticRunError(RuntimeError):
    """Raised when EXOTIC does not finish successfully."""


ProgressCallback = Callable[[int, str, ObservationMetadata | None], None]


def _safe_child(root: Path, relative: str) -> Path:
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
    paths = [
        path
        for path in job_path.rglob("*")
        if path.is_file() and "dataset" not in path.relative_to(job_path).parts
    ]
    priority = {"plot": 0, "report": 1, "image": 2, "package": 3, "other": 4, "log": 5}
    result = [
        Artifact(
            path=path.relative_to(job_path).as_posix(),
            name=path.name,
            kind=_kind(path),
            size=path.stat().st_size,
        )
        for path in paths
    ]
    return sorted(result, key=lambda item: (priority.get(item.kind, 9), item.name))


def _create_submission_package(output: Path) -> None:
    report = next(output.glob("AAVSO_*.txt"), None)
    plot = next(output.glob("FinalLightCurve_*.png"), None)
    fov = next(output.glob("temp/FOV_*_LinearStretch.png"), None)
    if report is None or plot is None:
        return
    package = output.parent / "submission.zip"
    with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.write(report, report.name)
        bundle.write(plot, plot.name)
        if fov is not None:
            bundle.write(fov, fov.name)


def quality_from_output(output: Path) -> QualityMetrics:
    limit = float(os.environ.get("EXORELAY_MAX_RESIDUAL_SCATTER_PERCENT", "10"))
    metrics = QualityMetrics(residual_scatter_limit_percent=limit)
    parameters = next((output / "temp").glob("FinalParams_*.json"), None)
    if parameters is None:
        return metrics
    try:
        payload = json.loads(parameters.read_text(encoding="utf-8"))
        values = payload.get("FINAL PLANETARY PARAMETERS", {})
    except (OSError, ValueError, AttributeError):
        return metrics

    def measurement(label: str) -> tuple[float | None, float | None]:
        raw = str(values.get(label, ""))
        match = re.search(r"(-?[0-9]+(?:\.[0-9]+)?)\s*\+/-\s*([0-9]+(?:\.[0-9]+)?)", raw)
        return (float(match.group(1)), float(match.group(2))) if match else (None, None)

    scatter_match = re.search(
        r"([0-9]+(?:\.[0-9]+)?)",
        str(values.get("Scatter in the residuals of the lightcurve fit is", "")),
    )
    depth, depth_uncertainty = measurement("Transit depth (Rp/Rs)^2")
    radius, radius_uncertainty = measurement("Ratio of Planet to Stellar Radius (Rp/R*)")
    comparison = str(values.get("Best Comparison Star", "")).strip() or None
    return QualityMetrics(
        residual_scatter_percent=float(scatter_match.group(1)) if scatter_match else None,
        residual_scatter_limit_percent=limit,
        comparison_star=comparison,
        transit_depth_percent=depth,
        transit_depth_uncertainty_percent=depth_uncertainty,
        radius_ratio=radius,
        radius_ratio_uncertainty=radius_uncertainty,
    )


def _validate_scientific_output(output: Path, stdout: str) -> None:
    report = next(output.glob("AAVSO_*.txt"), None)
    plot = next(output.glob("FinalLightCurve_*.png"), None)
    if report is None or plot is None:
        raise ExoticRunError("EXOTIC finished without a complete report and light-curve plot.")

    comparison = re.findall(r"Best Comparison Star:\s*(.+)", stdout)
    if comparison and comparison[-1].strip().lower() in {"none", "null", "n/a"}:
        raise ExoticRunError(
            "EXOTIC could not identify a usable comparison star. This reduction is not submission-ready."
        )

    scatter_values = re.findall(r"Residual scatter:\s*([0-9]+(?:\.[0-9]+)?)\s*%", stdout)
    if scatter_values:
        scatter = float(scatter_values[-1])
        maximum = float(os.environ.get("EXORELAY_MAX_RESIDUAL_SCATTER_PERCENT", "10"))
        if scatter > maximum:
            raise ExoticRunError(
                f"EXOTIC residual scatter was {scatter:.2f}%, above the {maximum:.2f}% quality limit. "
                "This reduction is not submission-ready."
            )

    report_text = report.read_text(encoding="utf-8", errors="replace")
    prior_match = re.search(r"^#PRIORS=.*?Rp/R\*=([0-9]+(?:\.[0-9]+)?)", report_text, re.MULTILINE)
    result_match = re.search(
        r"^#RESULTS=.*?Rp/R\*=([0-9]+(?:\.[0-9]+)?)\s*\+/-\s*([0-9]+(?:\.[0-9]+)?)",
        report_text,
        re.MULTILINE,
    )
    if prior_match and result_match:
        prior = float(prior_match.group(1))
        result = float(result_match.group(1))
        uncertainty = float(result_match.group(2))
        minimum_ratio = float(os.environ.get("EXORELAY_MIN_RADIUS_RATIO_FRACTION", "0.5"))
        maximum_ratio = float(os.environ.get("EXORELAY_MAX_RADIUS_RATIO_FRACTION", "2.0"))
        uncertainty_sigma = float(os.environ.get("EXORELAY_RADIUS_RATIO_SIGMA", "2"))
        accepted_low = prior * minimum_ratio
        accepted_high = prior * maximum_ratio
        measured_low = max(0, result - uncertainty_sigma * uncertainty)
        measured_high = result + uncertainty_sigma * uncertainty
        if measured_high < accepted_low or measured_low > accepted_high:
            raise ExoticRunError(
                f"EXOTIC measured Rp/R*={result:.3f} +/- {uncertainty:.3f}, inconsistent with the "
                f"published Rp/R*={prior:.3f} quality range. This reduction needs comparison-star review."
            )


def inspect_observation(request: ReductionRequest) -> ObservationMetadata:
    data_root = Path(os.environ.get("EXORELAY_DATA_ROOT", "/data")).resolve()
    work_root = Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")).resolve()
    archive = _safe_child(data_root, request.archive_path)
    job_path = _safe_child(work_root, request.job_id)
    dataset = job_path / "dataset"
    output = job_path / "output"
    job_path.mkdir(parents=True, exist_ok=True)
    if not archive.is_file():
        raise ExoticRunError("The uploaded NASA ZIP does not exist.")
    return prepare_observation(
        archive=archive,
        dataset=dataset,
        output=output,
        observer_code=request.observer_code,
    )


def run_reduction(request: ReductionRequest, progress: ProgressCallback) -> ReductionResult:
    work_root = Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")).resolve()
    job_path = _safe_child(work_root, request.job_id)
    output = job_path / "output"
    progress(6, "Checking NASA ZIP", None)
    metadata = inspect_observation(request)
    progress(16, f"Detected {metadata.target} in {metadata.frame_count} science frames", metadata)

    log_path = job_path / "exotic.log"
    progress(20, "Running EXOTIC 4.3.1", None)
    with log_path.open("w", encoding="utf-8", buffering=1) as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "exotic.exotic", "-red", metadata.initialization_path, "-nea"],
            cwd=job_path,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
            env={
                **os.environ,
                "MPLBACKEND": "Agg",
                "PYTHONUNBUFFERED": "1",
            },
        )
        try:
            return_code = process.wait(timeout=int(os.environ.get("EXORELAY_JOB_TIMEOUT", "7200")))
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.wait()
            log.write("\nEXOTIC exceeded the configured run time limit.\n")
            raise ExoticRunError("EXOTIC exceeded the configured run time limit.") from exc
    output_text = log_path.read_text(encoding="utf-8", errors="replace")
    if return_code != 0:
        tail = "\n".join(output_text.splitlines()[-8:])
        raise ExoticRunError(f"EXOTIC exited with code {return_code}. {tail}".strip())

    progress(94, "Checking scientific output", None)
    _validate_scientific_output(output, output_text)
    progress(96, "Packaging EXOTIC results", None)
    _create_submission_package(output)
    return ReductionResult(
        metadata=metadata,
        artifacts=_artifacts(job_path),
        quality=quality_from_output(output),
    )
