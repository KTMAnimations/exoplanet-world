"""Use the same Liverpool profiles as inspection, without importing a worker."""
import importlib.util
import json
import math
from pathlib import Path

from .automation import SubmissionError
from .models import SubmissionStatus

_source = Path(__file__).resolve().parents[2] / "worker/app/liverpool_metadata.py"
_spec = importlib.util.spec_from_file_location("liverpool_metadata", _source)
_profiles = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_profiles)


def setup_from_metadata(metadata):
    try:
        return _profiles.equipment_from_metadata(metadata)
    except ValueError as error:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, str(error)) from error


def validate_report(metadata, report):
    profile = _profiles.filter_profile(metadata.get("liverpool", {}))
    try:
        line = next(line for line in report.read_text(encoding="utf-8-sig").splitlines() if line.startswith("#FILTER-XC="))
        band = json.loads(line.split("=", 1)[1])
        bounds = [float(item["value"]) for item in band["fwhm"] if item["units"] == "nm"]
        correct = (profile is not None and band["name"] == "N/A" and band["desc"] == "Custom" and len(bounds) == 2
                   and all(math.isfinite(value) and abs(value - expected) <= .001 for value, expected in zip(bounds, profile["bounds_nm"])))
    except (StopIteration, KeyError, TypeError, ValueError):
        correct = False
    if not correct:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "This reduction used a different Liverpool passband. Review the filter and refit before submitting.")
