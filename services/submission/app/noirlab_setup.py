"""Use the same NOIRLab profiles as inspection, without importing a worker."""
import importlib.util
import json
from pathlib import Path

from .automation import SubmissionError
from .models import SubmissionStatus

_source = Path(__file__).resolve().parents[2] / "worker/app/noirlab_metadata.py"
_spec = importlib.util.spec_from_file_location("noirlab_metadata", _source)
_profiles = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_profiles)


def setup_from_metadata(metadata):
    try:
        return _profiles.equipment_from_metadata(metadata)
    except ValueError as error:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, str(error)) from error


def validate_report(metadata, report):
    """The report must name the verified standard passband: AAVSO code and EXOTIC description."""
    header = metadata.get("noirlab", {})
    code = _profiles.band(header, "science")
    try:
        lines = report.read_text(encoding="utf-8-sig").splitlines()
        band = json.loads(next(line for line in lines if line.startswith("#FILTER-XC=")).split("=", 1)[1])
        written = next(line for line in lines if line.startswith("#FILTER=")).split("=", 1)[1].strip()
        correct = (code is not None and str(header.get("NLBAND", "")) == code and band["name"] == code
                   and band["desc"] == _profiles.BANDS[code] and written == code)
    except (StopIteration, KeyError, TypeError, ValueError):
        correct = False
    if not correct:
        expected = f" The verified filter is {_profiles.BANDS[code]} ({code})." if code else ""
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH,
                              f"This reduction used a different NOIRLab passband.{expected} Review the filter and refit before submitting.")
