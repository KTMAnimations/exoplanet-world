"""The discovery sources a browser contributor runs, keyed as the server hashes them.

The worker compares this hash with app.discovery.evidence.scientific_sources();
any difference makes every browser contributor stop with "Reload to continue".
"""
import hashlib
import json
from pathlib import Path


def discovery_sources(discovery: Path) -> dict[str, bytes]:
    paths = [*discovery.glob("*.py"), *(discovery / "covariance").glob("*.py"), discovery / "covariance" / "frozen_policy.json"]
    return {path.relative_to(discovery).as_posix(): path.read_bytes() for path in sorted(paths)}


def source_sha256(sources: dict[str, bytes]) -> str:
    hashes = {name: hashlib.sha256(content).hexdigest() for name, content in sources.items()}
    return hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
