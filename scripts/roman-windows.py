#!/usr/bin/env python3
"""Print offline Earth-site follow-up windows from a trusted Roman result ZIP. No scheduling."""

import argparse
import csv
import io
import json
import sys
from pathlib import Path


def _csv(report):
    fields = (
        "source_id",
        "data_kind",
        "fit",
        "cycle",
        "start_utc",
        "mid_utc",
        "end_utc",
        "start_bjd_tdb",
        "mid_bjd_tdb",
        "end_bjd_tdb",
        "duration_hours",
        "timing_sigma_minutes",
        "timing_resolved",
        "timing_status",
        "fully_in_interval",
        "after_fit_baseline",
        "min_target_alt_deg",
        "max_sun_alt_deg",
        "samples",
        "max_step_minutes",
        "ra_deg",
        "dec_deg",
        "latitude_deg",
        "longitude_east_deg",
        "height_m",
        "earth_orientation",
        "epoch_bjd_tdb",
        "period_days",
        "metadata_sha256",
    )
    text = io.StringIO(newline="")
    writer = csv.DictWriter(
        text, fieldnames=fields, extrasaction="ignore", lineterminator="\n"
    )
    writer.writeheader()
    for window in report["windows"]:
        row = {**report, **window}
        if row["source_id"].lstrip().startswith(("=", "+", "-", "@")):
            row["source_id"] = "'" + row["source_id"]
        writer.writerow(row)
    return text.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("evidence", type=Path, metavar="RESULT.zip")
    parser.add_argument(
        "--latitude-deg",
        required=True,
        type=float,
        help="Geodetic latitude. North is positive.",
    )
    parser.add_argument(
        "--longitude-east-deg",
        required=True,
        type=float,
        help="East positive, from -180 to 180.",
    )
    parser.add_argument(
        "--height-m",
        required=True,
        type=float,
        help="Height above the WGS84 ellipsoid in metres.",
    )
    parser.add_argument(
        "--start-utc",
        required=True,
        help="Inclusive midpoint cutoff, e.g. 2026-07-01T00:00:00Z.",
    )
    parser.add_argument(
        "--end-utc",
        required=True,
        help="Exclusive midpoint cutoff up to 31 days later.",
    )
    parser.add_argument(
        "--refined",
        action="store_true",
        help="Require the saved joint fit instead of the discovery fit.",
    )
    parser.add_argument("--format", choices=("json", "csv"), default="json")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="New local output file. Defaults to standard output.",
    )
    options = vars(parser.parse_args())
    path, output_format = options.pop("output"), options.pop("format")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "worker"))
    try:
        from app.roman.observing_windows import observing_windows
    finally:
        sys.path.pop(0)
    try:
        result = observing_windows(**options)
        text = (
            _csv(result)
            if output_format == "csv"
            else json.dumps(result, indent=2, allow_nan=False) + "\n"
        )
        if path is None:
            sys.stdout.write(text)
        else:
            with path.open("x", encoding="utf-8", newline="") as stream:
                stream.write(text)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
