"""Correct documented LCO passbands using saved photometry and original priors."""
import hashlib
import ast
import importlib.util
import json
import shutil
import time
import zipfile
from pathlib import Path
from uuid import uuid4

import numpy as np

from .executions import check_cancelled
from .models import ObservationMetadata, ReductionResult
from .observing_setup import refresh_lco_setup
from .lco_filters import filter_profile
from .report_refit import parse_report
from .runner import _native_output, _artifacts, _create_submission_package, run_initialized


def copy_field_of_view(source: Path, output: Path) -> bool:
    """EXOTIC normally writes its field images inside output/temp."""
    copied = False
    for image in source.rglob("FOV_*"):
        if not image.is_file() or image.suffix.lower() not in {".png", ".pdf"}:
            continue
        destination = output / image.relative_to(source)
        if not destination.exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(image, destination)
            copied = True
    return copied


def restore_filter_refit_field(root: Path) -> bool:
    """Recover field images omitted by the first filter-refit release.

    Only a verified, preserved original from this observation can supply them.
    The fitted report and measurements are never replaced.
    """
    output = root / "output"
    current = _native_output(output, "AAVSO_*.txt")
    if current is None:
        return False
    field = _native_output(output, "FOV_*LinearStretch*.png")
    if field is not None:
        try:
            with zipfile.ZipFile(root / "submission.zip") as package:
                if field.name in package.namelist():
                    return False
        except (OSError, zipfile.BadZipFile):
            pass
        _create_submission_package(output)
        return True
    parsed = parse_report(current)
    for manifest_path in (root / "filter-refits").glob("*/manifest.json"):
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError, ValueError):
            continue
        if manifest.get("mode") != "EXOTIC -pre -ov" or manifest.get("planet_name") != parsed["planet_name"]:
            continue
        if manifest.get("bounds") != [parsed["filter_min_nm"], parsed["filter_max_nm"]]:
            continue
        for previous in (root / "previous-attempts").glob("*/output"):
            original = _native_output(previous, "AAVSO_*.txt")
            if original is None or hashlib.sha256(original.read_bytes()).hexdigest() != manifest.get("original_report_sha256"):
                continue
            if _native_output(previous, "FOV_*LinearStretch*.png") is None:
                continue
            copy_field_of_view(previous, output)
            _create_submission_package(output)
            return True
    return False


def original_parameters(root: Path, parsed: dict) -> dict:
    from exotic.api.nea import NASAExoplanetArchive
    from .exotic_catalog_cache import valid_rows
    snapshot = json.loads((root / "nasa-parameters.json").read_text())
    rows = snapshot.get("rows")
    identity = {"planet_name": parsed["planet_name"], "host_name": parsed["host_star"]}
    if not valid_rows(rows, identity):
        raise ValueError("The original fit's verified NASA parameter snapshot is missing or incomplete.")
    # Use EXOTIC's own conversion of its saved selection (including radius and
    # uncertainty calculations), without constructing a client or querying NASA.
    archive = object.__new__(NASAExoplanetArchive)
    archive._get_params(dict(rows[0]))
    return labelled_parameters(archive.pl_dict)


def labelled_parameters(values: dict) -> dict:
    """EXOTIC's catalog values under the names its initialization file uses, by its own mapping."""
    source = Path(importlib.util.find_spec("exotic.inputs").origin)
    tables = [node.value for node in ast.walk(ast.parse(source.read_text()))
              if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)
              and any(isinstance(target, ast.Name) and target.id == "planet_params" for target in node.targets)]
    if len(tables) != 1:
        raise ValueError("The pinned EXOTIC parameter mapping could not be verified.")
    labels = ast.literal_eval(tables[0])
    result = {}
    for key, label in labels.items():
        value = values[key]
        if key not in {"pName", "sName"} and not np.isfinite(value):
            if key not in {"dist", "pm_ra", "pm_dec"}:
                raise ValueError("The saved stellar/orbital parameters are incomplete; review them before refitting.")
            value = 0  # Same optional-field handling as the pinned CLI.
        result[label[0] if isinstance(label, tuple) else label] = value
    return result


def review_filter_refit(root: Path, observer_code: str) -> dict:
    setup = refresh_lco_setup(root)
    profile = filter_profile(setup["lco"])
    if profile is None or not profile.get("strict"):
        return {"required": False}
    bounds = profile["bounds_nm"]
    report = _native_output(root / "output", "AAVSO_*.txt")
    if report is None:
        raise ValueError("The saved light curve is missing.")
    parsed = parse_report(report)
    if parsed["observer_code"] != observer_code:
        raise ValueError("Sign into the AAVSO account matching this observation.")
    original = [parsed["filter_min_nm"], parsed["filter_max_nm"]]
    return {"required": any(abs(a - b) > .1 for a, b in zip(original, bounds)),
            "filter": setup["lco"]["FILTER"], "old_bounds": original, "bounds": list(bounds),
            "planet_name": parsed["planet_name"],
            "source": profile["source"], "revision": parsed["revision"], "points": len(parsed["rows"])}


def prepare_filter_refit(root: Path, observer_code: str, expected_revision: str):
    from .result_storage import restore_results
    restore_results(root)
    review = review_filter_refit(root, observer_code)
    if not review["required"]:
        raise ValueError("This observation already uses the documented filter bounds.")
    if review["revision"] != expected_revision:
        raise ValueError("The saved result changed. Reload before refitting.")
    report = _native_output(root / "output", "AAVSO_*.txt")
    parsed = parse_report(report)
    initialization = json.loads((root / "inits.json").read_text())
    if initialization["user_info"]["AAVSO Observer Code (blank if none)"] != observer_code:
        raise ValueError("The original settings belong to a different AAVSO account.")
    initialization["planetary_parameters"] = original_parameters(root, parsed)
    # These stellar/orbital values already produced the original completed fit;
    # keep them, including their uncertainties. No new NASA lookup is required.
    workspace = root / "filter-refits" / uuid4().hex
    output = workspace / "output"
    output.mkdir(parents=True)
    shutil.copy2(report, workspace / "original-report.txt")
    np.savetxt(workspace / "input.txt", np.asarray(parsed["rows"]), delimiter=",", fmt="%.17g")
    copy_field_of_view(root / "output", output)
    info = initialization["user_info"]
    info["Directory to Save Plots"] = str(output)
    # A custom passband must not be overridden by an EXOTIC standard alias.
    info["Filter Name (aavso.org/filters)"] = "Custom"
    info["Observing Notes"] = (info.get("Observing Notes", "") +
        f" Filter refit with saved photometry; {review['filter']} bounds corrected from "
        f"{review['old_bounds']} to {review['bounds']} nm using {review['source']}. Images were not reduced again.")
    initialization["optional_info"].update({
        "Pre-reduced File:": str(workspace / "input.txt"),
        "Pre-reduced File Time Format (BJD_TDB, JD_UTC, MJD_UTC)": "BJD_TDB",
        "Pre-reduced File Units of Flux (flux, magnitude, millimagnitude)": "flux",
        "Comparison Star used in Photometry (leave blank if none)": parsed["comp_star"] or {},
        "Filter Minimum Wavelength (nm)": review["bounds"][0], "Filter Maximum Wavelength (nm)": review["bounds"][1],
    })
    (workspace / "inits.json").write_text(json.dumps(initialization, allow_nan=False))
    (workspace / "manifest.json").write_text(json.dumps({**review, "mode": "EXOTIC -pre -ov",
        "original_report_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
        "photometry": "original report time/flux/error/airmass; fitted detrend column omitted"}, indent=2))
    return workspace, initialization, review


def publish_filter_refit(root: Path, workspace: Path, initialization: dict, review: dict):
    """Keep the old result until a complete new plot/report/package exists."""
    previous = root / "previous-attempts" / str(time.time_ns())
    previous.mkdir(parents=True)
    metadata_files = [name for name in ("inits.json", "reduction-selection.json") if (root / name).is_file()]
    for name in metadata_files:
        shutil.copy2(root / name, previous / name)
    promoted = []
    try:
        for name in ("output", "submission.zip"):
            (root / name).rename(previous / name)
            promoted.append(name)
            (workspace / name).rename(root / name)
        initialization["user_info"]["Directory to Save Plots"] = str(root / "output")
        (root / "inits.json").write_text(json.dumps(initialization, allow_nan=False))
        if (root / "reduction-selection.json").exists():
            selection = json.loads((root / "reduction-selection.json").read_text())
            selection.update(filter_min_nm=review["bounds"][0], filter_max_nm=review["bounds"][1])
            (root / "reduction-selection.json").write_text(json.dumps(selection))
    except BaseException:
        for name in reversed(promoted):
            if (root / name).exists():
                (root / name).rename(workspace / name)
            (previous / name).rename(root / name)
        for name in metadata_files:
            shutil.copy2(previous / name, root / name)
        raise


def run_filter_refit(root: Path, observer_code: str, revision: str, metadata: ObservationMetadata, progress, cancelled=None):
    check_cancelled(cancelled)
    workspace, initialization, review = prepare_filter_refit(root, observer_code, revision)
    refit_metadata = metadata.model_copy(update={"initialization_path": str(workspace / "inits.json")})
    progress(16, f"Refitting {review['points']} saved measurements with the documented filter", None)
    result = run_initialized(workspace, refit_metadata, True, progress, cancelled, log_path=root / "exotic.log")
    # Verify the newly fitted report, not just its initialization, before replacing
    # anything the user can submit. A native alias/units regression fails closed.
    report = _native_output(workspace / "output", "AAVSO_*.txt")
    parsed = parse_report(report)
    if parsed["observer_code"] != observer_code or parsed["planet_name"] != review["planet_name"]:
        raise ValueError("The refitted report does not match this observation; the previous result was kept.")
    if any(abs(parsed[key] - value) > .1 for key, value in zip(("filter_min_nm", "filter_max_nm"), review["bounds"])):
        raise ValueError("EXOTIC did not retain the corrected filter bounds; the previous result was kept.")
    check_cancelled(cancelled)
    publish_filter_refit(root, workspace, initialization, review)
    return ReductionResult(metadata=metadata, artifacts=_artifacts(root), quality=result.quality)
