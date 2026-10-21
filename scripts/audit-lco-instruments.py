#!/usr/bin/env python3
"""Read-only equipment audit: public inventory or a pinned public-FITS snapshot."""
from html.parser import HTMLParser
import argparse
import copy
import json
from pathlib import Path
import re
import sys
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/worker"))
from app.lco_equipment import setup_from_metadata, equipment_readiness, MUSCAT

STATUS = "https://lco.global/observatory/status/"
INVENTORY = "https://observe.lco.global/api/instruments/"
KNOWN_TYPES = {"0M4-SCICAM-QHY600", "1M0-SCICAM-SINISTRO", "2M0-SCICAM-MUSCAT"}
REVIEWED = {"ep01": "Historical MuSCAT detector; passband known but hardware setup needs review.",
            "ep60": "Sophia commissioning; verify the new camera's hardware before automatic setup."}


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, _attrs):
        if tag in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, value):
        if not self.hidden:
            self.parts.append(value)


def camera_status(camera, snapshot):
    if camera in REVIEWED:
        return {"status": "review", "reason": REVIEWED[camera]}
    if re.fullmatch(r"(?:ff|kb|fs|en|ef)[0-9]{2}", camera):
        return {"status": "review", "reason": "Legacy imaging, guiding or spectroscopy; no automatic hardware profile."}
    if camera in {"mc03", "mc04"}:
        return {"status": "multi-camera", "reason": "MuSCAT parent instrument; individual FITS epXX channels are checked separately."}
    cases = snapshot["cases"]
    if re.fullmatch(r"sq[0-9]{2}", camera):
        metadata = copy.deepcopy(cases[0]["metadata"])
    elif re.fullmatch(r"fa[0-9]{2}", camera):
        metadata = copy.deepcopy(next(case["metadata"] for case in cases if case["metadata"]["lco"]["INSTRUME"] == "fa11"))
    else:
        site = next((site for site, cameras in MUSCAT.items() if camera in cameras), None)
        if site is None:
            return {"status": "unreviewed", "reason": "New camera identity needs a documented hardware decision."}
        metadata = copy.deepcopy(next(case["metadata"] for case in cases if case["metadata"]["lco"]["INSTRUME"] == "ep02"))
        metadata["lco"].update(SITEID=site, FILTER={"g":"gp","r":"rp","i":"ip","zs":"zs"}[MUSCAT[site][camera]])
        metadata["filter"] = metadata["lco"]["FILTER"]
    metadata["lco"]["INSTRUME"] = camera
    profile = equipment_readiness(metadata)
    return {"status": "automatic" if profile["status"] == "automatic" else "unreviewed",
            **({"camera_model": profile["camera"]} if "camera" in profile else {"reason": profile["message"]})}


def audit(snapshot, cameras, types):
    issues = []
    for name in ("lco-instruments.json", "lco_filters.py", "lco_equipment.py"):
        if (ROOT / "services/worker/app" / name).read_bytes() != (ROOT / "services/submission/app" / name).read_bytes():
            issues.append(f"Worker/submission definitions differ: {name}")
    for case in snapshot["cases"]:
        profile = setup_from_metadata(case["metadata"])
        for key, expected in case["expected"].items():
            if profile[key] != expected:
                issues.append(f"Public FITS {case['source']['filename']}: {key} differs from documented hardware")
    if not cameras or not types:
        issues.append("The provider inventory is empty or unreadable")
    for name in set(types) - KNOWN_TYPES:
        issues.append(f"New public imaging instrument needs review: {name}")
    channels = {camera for cameras in MUSCAT.values() for camera in cameras}
    rows = [{"id": camera, **camera_status(camera, snapshot)} for camera in sorted(set(cameras) | channels)]
    issues.extend(f"Unreviewed camera: {row['id']}" for row in rows if row["status"] == "unreviewed")
    return {"sources": [STATUS, INVENTORY], "public_imaging_types": types, "cameras": rows, "issues": issues}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    snapshot = json.loads((ROOT / "services/worker/tests/fixtures/lco-equipment-inventory.json").read_text())
    cameras, types = snapshot["deployed_cameras"], snapshot["public_imaging_types"]
    if not args.offline:
        with urlopen(STATUS, timeout=20) as response:
            parser = VisibleText(); parser.feed(response.read().decode())
        cameras = sorted(set(re.findall(r"\b[a-z]{2}\d{2}\b", " ".join(parser.parts))))
        with urlopen(INVENTORY, timeout=20) as response:
            inventory = json.load(response)
        types = sorted(name for name, value in inventory.items()
                       if re.match(r"^(?:0M4|1M0|2M0)-", name) and value.get("type") == "IMAGE")
    result = audit(snapshot, cameras, types)
    print(json.dumps({"mode": "snapshot" if args.offline else "live", **result}, indent=2))
    return bool(result["issues"])


if __name__ == "__main__":
    raise SystemExit(main())
