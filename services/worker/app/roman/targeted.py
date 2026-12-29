"""Position-based WFI follow-up. Resolve the source inside its owning workspace."""

from __future__ import annotations

from .config import utc_time
from .files import optional, read, record
from .models import Source


def _origin(workspace, ref):
    if (
        not isinstance(ref, dict)
        or set(ref) != {"run_id", "result_id"}
        or not all(isinstance(value, str) for value in ref.values())
    ):
        raise ValueError("Choose a saved result for this position.")
    path = workspace.path(ref["run_id"])
    rev, row, _ = record(path, ref["result_id"])
    source = Source(**row["source"])
    if read(path / "state.json")["data_kind"] == "synthetic":
        raise ValueError("Choose an observed source for the archive query.")
    if source.ra_deg is None or source.dec_deg is None:
        raise ValueError("The source has no ICRS position.")
    return source, rev


def sky_query(workspace, payload):
    """Keep identifiers and the roster local. Only coordinates and dates leave here."""
    if set(payload) - {"background", "sky_origin", "start_utc", "end_utc"}:
        raise ValueError(
            "Sky coverage checks accept only a saved source and UTC bounds."
        )
    source, rev = _origin(workspace, payload["sky_origin"])
    dates = {}
    for key in ("start_utc", "end_utc"):
        if key in payload:
            value = payload[key]
            if not isinstance(value, str) or len(value) > 40:
                raise ValueError("Use an explicit UTC date.")
            utc_time(value)
            dates[key] = value
    if len(dates) == 2 and utc_time(dates["start_utc"]) >= utc_time(dates["end_utc"]):
        raise ValueError("The start must precede the exclusive end.")
    manifest = optional(rev / "manifest.json", {})
    return {
        "sky_origin": payload["sky_origin"],
        "ra_deg": source.ra_deg,
        "dec_deg": source.dec_deg,
        "used": [p["dataset"] for p in manifest.get("products", [])],
        **dates,
    }


def sky_summary(cfg, *, cancel, progress):
    from .sky_history import sky_history

    summary = sky_history(
        cfg["ra_deg"],
        cfg["dec_deg"],
        limit=500,
        start_utc=cfg.get("start_utc"),
        end_utc=cfg.get("end_utc"),
        cancel=cancel,
        progress=progress,
    )
    used = set(cfg["used"])
    for group in summary["groups"]:
        additional = [key for key in group["datasets"] if key not in used]
        # A partially measured visit can contain both old and new exposures.
        group["additional_datasets"] = additional
        additional_visits = {name[1:20] for name in additional}
        group["additional_visits"] = [
            visit for visit in group["visits"] if visit in additional_visits
        ]
        group["in_original"] = len(group["datasets"]) - len(additional)
    return summary


def create_target(workspace, payload):
    """Use a single frozen source, including any proper motion and host metadata."""
    if set(payload) != {"target_origin", "selection"}:
        raise ValueError("Choose a saved result and a WFI selection.")
    selected = payload["selection"]
    if (
        not isinstance(selected, dict)
        or not selected.get("visits")
        or not selected.get("datasets")
        or not {"program", "band", "detector", "visits", "product", "max_exposures"}
        <= set(selected)
        or set(selected)
        - {
            "program",
            "band",
            "detector",
            "visits",
            "datasets",
            "product",
            "max_exposures",
            "ramp_policy",
        }
    ):
        raise ValueError(
            "Choose WFI visits, detector, band, product and exposure limit."
        )
    ref = payload["target_origin"]
    source, _ = _origin(workspace, ref)
    config = {
        **selected,
        "mode": "archive",
        "max_sources": 1,
        "name": f"WFI follow-up · {source.source_id[:60]}",
        "ra_deg": source.ra_deg,
        "dec_deg": source.dec_deg,
    }
    return workspace.create(config, _target={"origin": ref, "source": source})
