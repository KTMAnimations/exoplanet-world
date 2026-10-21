"""Explicit maintainer command: pin upstream Python source archives and hashes."""
import json
from pathlib import Path
from urllib.request import urlopen

root = Path(__file__).resolve().parent.parent / "services/browser_runner"
entries = []
for line in (root / "requirements.txt").read_text().splitlines():
    if not line or line.startswith("#"):
        continue
    name, version = line.split("==")
    with urlopen(f"https://pypi.org/pypi/{name}/{version}/json") as response:
        release = json.load(response)
    pure = [item for item in release["urls"] if item["filename"].endswith("-none-any.whl")]
    item = (pure or [item for item in release["urls"] if item["packagetype"] == "sdist"])[0]
    entries.append({"name": name, "version": version, "url": item["url"],
                    "sha256": item["digests"]["sha256"], "filename": item["filename"]})
(root / "dependencies.lock.json").write_text(json.dumps(entries, indent=2) + "\n")
