from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable


class ExoticRunError(RuntimeError):
    """Raised when EXOTIC does not finish successfully."""


ProgressCallback = Callable[[int, str], None]


def _safe_child(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        raise ExoticRunError("Requested path is outside the worker data root.")
    return candidate


def run_reduction(
    *,
    job_id: str,
    dataset_directory: str,
    initialization: dict[str, Any],
    demo: bool,
    progress: ProgressCallback,
) -> list[str]:
    data_root = Path(os.environ.get("TRANSITBRIDGE_DATA_ROOT", "/data")).resolve()
    work_root = Path(os.environ.get("TRANSITBRIDGE_WORK_ROOT", "/work")).resolve()
    dataset_path = _safe_child(data_root, dataset_directory)
    job_path = _safe_child(work_root, job_id)
    job_path.mkdir(parents=True, exist_ok=True)

    initialization = dict(initialization)
    initialization.setdefault("Directory with FITS files", str(dataset_path))
    inits_path = job_path / "inits.json"
    inits_path.write_text(json.dumps(initialization, indent=2), encoding="utf-8")

    if demo:
        progress(18, "FITS headers indexed")
        progress(43, "Astrometric solution locked")
        progress(71, "Aperture photometry complete")
        progress(94, "Transit model converged")
        result_path = job_path / "demo-result.json"
        result_path.write_text(
            json.dumps(
                {
                    "target": initialization.get("Planet Name", "Demo target"),
                    "mid_transit_bjd_tdb": 2461313.7482,
                    "depth_percent": 1.21,
                    "residual_rms_mmag": 2.7,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return [str(result_path)]

    if not dataset_path.is_dir():
        raise ExoticRunError("The mounted dataset directory does not exist.")

    progress(8, "Starting EXOTIC")
    completed = subprocess.run(
        ["exotic", "-red", str(inits_path)],
        cwd=job_path,
        capture_output=True,
        text=True,
        timeout=int(os.environ.get("TRANSITBRIDGE_JOB_TIMEOUT", "7200")),
        check=False,
        env={
            **os.environ,
            "MPLBACKEND": "Agg",
            "PYTHONUNBUFFERED": "1",
        },
    )
    (job_path / "stdout.log").write_text(completed.stdout, encoding="utf-8")
    (job_path / "stderr.log").write_text(completed.stderr, encoding="utf-8")

    if completed.returncode != 0:
        raise ExoticRunError(
            f"EXOTIC exited with code {completed.returncode}. See stderr.log."
        )

    artifacts = [
        str(path)
        for path in job_path.rglob("*")
        if path.is_file() and path.name != "inits.json"
    ]
    return artifacts
