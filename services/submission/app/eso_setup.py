"""Use the same SPECULOOS profiles as inspection, without importing a worker."""
import importlib.util
import json
import math
from pathlib import Path

from .automation import SubmissionError
from .models import SubmissionStatus

_source = Path(__file__).resolve().parents[2] / "worker/app/eso_metadata.py"
_spec = importlib.util.spec_from_file_location("eso_metadata", _source)
_profiles = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_profiles)


def setup_from_metadata(metadata):
    try:
        return _profiles.equipment_from_metadata(metadata)
    except ValueError as error:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, str(error)) from error


def validate_report(metadata, report):
    """The report names the AAVSO Sloan band and EXOTIC passband of the original filter, or for I+z EXOTIC's
    custom form (N/A, "Custom") with the reviewed passband."""
    profile = _profiles.filter_profile(metadata.get("eso", {}))
    try:
        lines = report.read_text(encoding="utf-8-sig").splitlines()
        line = next(line for line in lines if line.startswith("#FILTER-XC="))
        band = json.loads(line.split("=", 1)[1])
        bounds = [float(item["value"]) for item in band["fwhm"] if item["units"] == "nm"]
        written = [line.split("=", 1)[1].strip() for line in lines if line.startswith("#FILTER=")]
        correct = (profile is not None and band["name"] == profile["code"] and band["desc"] == ("Custom" if profile["custom"] else profile["name"])
                   and all(code == profile["code"] for code in written) and len(bounds) == 2
                   and all(math.isfinite(value) and abs(value - expected) <= .001 for value, expected in zip(bounds, profile["bounds_nm"])))
    except (StopIteration, KeyError, TypeError, ValueError):
        correct = False
    if not correct:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "This reduction used a different SPECULOOS passband. Review the filter and refit before submitting.")
