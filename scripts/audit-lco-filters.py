#!/usr/bin/env python3
"""Read-only comparison of the public LCO imaging inventory and our profiles."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/worker"))
from app.lco_filters import CATALOG, filter_profile, filter_review_note


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Use the audited provider snapshot instead of the live public API")
    args = parser.parse_args()
    snapshot = json.loads((ROOT / "services/worker/tests/fixtures/lco-filter-inventory.json").read_text())
    if args.offline:
        instruments = snapshot["instruments"]
    else:
        import requests
        response = requests.get(snapshot["source"], timeout=(5, 20))
        response.raise_for_status()
        payload = response.json()
        instruments = {name: payload[name]["optical_elements"].get("filters", []) for name in snapshot["instruments"]}
    rows, unreviewed = {}, []
    for instrument, filters in instruments.items():
        qhy = "QHY" in instrument
        for element in filters:
            code = element["code"]
            header = {"ORIGIN": "LCOGT", "SITEID": "ogg" if qhy else "lsc", "TELID": "0m4c" if qhy else "1m0a",
                      "INSTRUME": "sq30" if qhy else "fa15", "FILTER": code}
            profile = filter_profile(header)
            rows[code] = {"code": code, "status": "autofill" if profile else "review",
                          **({"name": profile["name"], "bounds_nm": profile["bounds_nm"], "source": profile["source"]}
                             if profile else {"reason": filter_review_note(header)})}
            if not profile and code not in CATALOG["manual_elements"]:
                unreviewed.append({"instrument": instrument, "code": code})
    for camera, code in (("ep04", "g_narrow"), ("ep02", "Na_D"), ("ep03", "i_narrow"), ("ep05", "z_narrow")):
        profile = filter_profile({"ORIGIN": "LCOGT", "SITEID": "ogg", "TELID": "2m0a", "INSTRUME": camera, "FILTER": code})
        rows[code] = {"code": code, "status": "autofill", "name": profile["name"], "bounds_nm": profile["bounds_nm"], "source": profile["source"]}
    print(json.dumps({"source": snapshot["source"], "mode": "snapshot" if args.offline else "live",
                      "autofill": sum(row["status"] == "autofill" for row in rows.values()),
                      "review": sum(row["status"] == "review" for row in rows.values()),
                      "unreviewed": unreviewed, "filters": sorted(rows.values(), key=lambda row: row["code"])}, indent=2))
    return bool(unreviewed)


if __name__ == "__main__":
    raise SystemExit(main())
