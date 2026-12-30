"""Operator enrollment and first-field selection for public program 1420.

Enrollment goes through the ordinary per-owner limits and work queue. The
HTTP API never accepts an owner override, a fast interval or a mail address.
"""

import argparse
from collections import Counter
import datetime as dt
import json
from pathlib import Path
import re
from uuid import UUID, uuid4

from . import mast_http
from .config import utc_string
from .files import lock, optional, save

INTERVAL = 60


def enroll(ws, kind):
    """An operator retry must not duplicate a run or reactivate a stopped watch."""
    if not ws.hosted or kind not in {"image", "catalog"}:
        raise ValueError("Expected a hosted image or catalog watch.")
    with lock(ws.root / ".enroll"):
        for run in ws.list_runs():
            if run.get("release_product") == kind:
                return run
        end = dt.datetime.now(dt.UTC)
        return ws.create(
            dict(
                name="1420 · F146 " + ("images" if kind == "image" else "catalogs"),
                mode="archive",
                program=1420,
                watch=True,
                search="both",
                product=kind,
                band="F146",
                detector="WFI06",
                start_utc=utc_string(end - dt.timedelta(days=14)),
                end_utc=utc_string(end),
                max_sources=1000,
                max_exposures=200 if kind == "image" else 2000,
                **({"ramp_policy": "recovered"} if kind == "image" else {}),
            ),
            _release=True,
        )


def review_order(row):
    """Prioritize time-sensitive features. Keep the ledger's S/N order within groups."""
    disposition = row.get("disposition")
    if disposition in {"anomaly", "rising"}:
        return 0
    if disposition == "review" and (
        row["kind"] == "short_lens"
        or (row["kind"] == "transit" and row.get("event_count", 0) >= 3)
    ):
        return 1
    return 2


def detectors(cancel, progress):
    # Before there is a footprint, read one small page across all detectors.
    # A file-set hit is only a hint. discover_products checks access, level,
    # exact product identity and the exposure interval before any transfer.
    query = dict(
        conditions=[
            {"program": 1420},
            {"dataset_category": "detector"},
            {"exposure_type": "WFI_IMAGE"},
            {"optical_element": "F146"},
        ],
        skip_count=False,
        select_cols=[
            "program",
            "detector",
            "optical_element",
            "fileSetName",
            "exposure_start_time",
        ],
        sort_by=["exposure_start_time", "fileSetName"],
        sort_desc=[True, True],
        limit=128,
        offset=0,
    )
    with mast_http.session() as client:
        page = mast_http.query(
            client, "search", query, cancel=cancel, progress=progress
        )
    rows = page.get("results")
    total = page.get("totalResults")
    if (
        type(total) is not int
        or total < 0
        or not isinstance(rows, list)
        or len(rows) != min(128, total)
    ):
        raise mast_http.ArchiveError("Incomplete program 1420 detector page.")
    counts = Counter()
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.get("program") != 1420
            or row.get("optical_element") != "F146"
            or not isinstance(row.get("detector"), str)
            or not re.fullmatch(r"WFI(0[1-9]|1[0-8])", row["detector"])
        ):
            raise mast_http.ArchiveError("Unexpected program 1420 detector metadata.")
        counts[row["detector"]] += 1
    return sorted(counts, key=lambda k: (-counts[k], k != "WFI06", k)), total


def select_field(job, progress):
    """Bind the first verified field before constructing the source roster."""
    from .acquisition import discover_products
    from .inventory import pointing_groups

    cfg = job.cfg
    choices, total = detectors(job.check, progress)
    if not choices:
        return [], dict(
            program=1420,
            band="F146",
            total_datasets=0,
            returned_products=0,
            checked_utc=utc_string(),
            truncated=False,
            complete=True,
            bytes=0,
        )
    # If a detector only has lower-level products, try another on the next poll.
    prior = optional(job.path / "poll.json", {}).get("audit", {})
    index = prior.get("next_detector", 0) % len(choices)
    selection = {**cfg, "detector": choices[index]}
    kwargs = dict(rolling=True, cancel=job.check, progress=progress)
    sample, audit = discover_products(
        {**selection, "max_exposures": min(cfg["max_exposures"], 128)}, **kwargs
    )
    audit.update(next_detector=index + 1, program_f146_datasets=total)
    if not sample:
        return [], audit
    groups, _ = pointing_groups(sample)
    field = groups[0]
    selection.update(ra_deg=field["ra_deg"], dec_deg=field["dec_deg"])
    products, focused = discover_products(selection, **kwargs)
    if not products:
        raise mast_http.ArchiveError("The public pointing changed during selection.")
    job.check()
    # This can run only before the first revision. Once saved, every poll
    # uses exactly this detector and sky position, including after a restart.
    save(job.path / "config.json", selection, sync=True)
    cfg.update(selection)
    focused.update(program_f146_datasets=total, initial_pointing=field)
    return products, focused


def registered(root: Path):
    """Resolve the existing service runs without enrolling or restarting anything."""
    from .workspace import Workspace

    directory = root / ".roman"
    marker = optional(directory / ".release-1420.json")
    if not marker:
        raise FileNotFoundError("Program 1420 is not registered.")
    owner = str(UUID(marker["owner"]))
    path = directory / owner
    if path.is_symlink() or not path.is_dir():
        raise FileNotFoundError("Registered watch workspace unavailable.")
    runs = Workspace(path, hosted=True).list_runs()
    settings = {"owner": owner}
    for kind in ("image", "catalog"):
        matches = [r for r in runs if r.get("release_product") == kind]
        if len(matches) != 1:
            raise FileNotFoundError("Registered watch unavailable.")
        settings[kind] = matches[0]["id"]
    return settings


def provision(root: Path):
    """Allocate an isolated service workspace once. No site account is created."""
    from .workspace import Workspace

    if not root.is_dir() or not root.is_absolute():
        raise ValueError("Expected the absolute worker root.")
    directory = root / ".roman"
    directory.mkdir(mode=0o700, exist_ok=True)
    with lock(directory / ".release-lock"):
        marker = directory / ".release-1420.json"
        registration = optional(marker)
        if registration is None:
            owner = str(uuid4())
            (directory / owner).mkdir(mode=0o700)
            save(marker, {"owner": owner}, sync=True)
        else:
            owner = str(UUID(registration["owner"]))
            if (directory / owner).is_symlink() or not (directory / owner).is_dir():
                raise ValueError("Registered watch workspace unavailable.")
        ws = Workspace(directory / owner, hosted=True)
        return {
            "owner": owner,
            **{kind: enroll(ws, kind)["id"] for kind in ("image", "catalog")},
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Existing production work root")
    args = parser.parse_args()
    print(json.dumps(provision(args.root), sort_keys=True))
