"""AAVSO errors for shared LCO equipment profiles and fitted-passband checks."""
import json
import math
from .automation import SubmissionError
from .models import SubmissionStatus
from .lco_filters import filter_profile
from .lco_equipment import MUSCAT, equipment_label, setup_from_metadata as equipment_from_metadata


def setup_from_metadata(metadata):
    try:
        return equipment_from_metadata(metadata)
    except ValueError as error:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, str(error)) from error


def validate_report(metadata, report):
    """Do not publish a known camera/filter with a different fitted passband."""
    header = metadata.get("lco", {})
    profile = filter_profile(header)
    if profile is None or not profile.get("strict"):
        return
    expected = profile["bounds_nm"]
    try:
        line = next(line for line in report.read_text(encoding="utf-8-sig").splitlines() if line.startswith("#FILTER-XC="))
        values = json.loads(line.split("=", 1)[1])["fwhm"]
        bounds = [float(value["value"]) for value in values if value["units"] == "nm"]
        correct = len(bounds) == 2 and all(math.isfinite(value) and abs(value - want) <= .1 for value, want in zip(bounds, expected))
    except (StopIteration, KeyError, TypeError, ValueError):
        correct = False
    if not correct:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH,
                              f"This LCO {header['FILTER']} reduction used different wavelength bounds. "
                              f"The verified profile uses {expected[0]:g}–{expected[1]:g} nm. Review the filter and refit before submitting; no results were uploaded.")
