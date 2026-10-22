"""Refresh the NASA transiting-host and TESS candidate reference snapshot."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services/worker"))
from app.lco_host_catalog import CATALOG_VERSION, QUERIES, build_catalog


def refresh():
    tables = {}
    for key, query in QUERIES.items():
        url = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?" + urllib.parse.urlencode({"query": query, "format": "json"})
        with urllib.request.urlopen(url, timeout=60) as response:
            tables[key] = json.loads(response.read(8 * 1024 * 1024))
        if not isinstance(tables[key], list) or len(tables[key]) < 5000:
            raise ValueError("NASA returned an incomplete table; existing catalog preserved")
    data = {"version": CATALOG_VERSION, "retrieved": datetime.now(timezone.utc).date().isoformat(),
            "source": "https://exoplanetarchive.ipac.caltech.edu/TAP/sync", "queries": QUERIES,
            "hosts": build_catalog(tables["confirmed"], tables["toi"])}
    destination = ROOT / "services/worker/app/lco-hosts.json"
    temporary = destination.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
    temporary.replace(destination)
    print(f"Saved {len(data['hosts'])} confirmed/candidate hosts, {data['retrieved']}")


if __name__ == "__main__":
    refresh()
