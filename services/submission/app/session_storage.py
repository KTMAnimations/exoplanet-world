"""Private, expiring AAVSO browser cookies; never usernames or passwords."""
import json
import os
import re
import time
from pathlib import Path
from uuid import uuid4


def root() -> Path:
    work = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work")))
    default = work.parent / "submission-cache" / "aavso-sessions" if work.parent != Path("/") else Path.home() / ".cache" / "aavso-sessions"
    return Path(os.environ.get("EXOPLANET_WORLD_AAVSO_SESSION_ROOT", os.environ.get("EXORELAY_AAVSO_SESSION_ROOT", str(default))))


def session_path(token: str) -> Path | None:
    return root() / f"{token}.json" if re.fullmatch(r"[a-zA-Z0-9_-]{40,100}", token) else None


def save(token: str, payload: dict) -> None:
    path = session_path(token)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    for stale in path.parent.glob("*.json"):
        try:
            if json.loads(stale.read_text()).get("expires_at", 0) <= time.time():
                stale.unlink(missing_ok=True)
        except (OSError, ValueError):
            continue
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with open(temporary, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            json.dump(payload, file)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load(token: str, owner: str) -> dict | None:
    path = session_path(token)
    if path is None:
        return None
    try:
        payload = json.loads(path.read_text())
        if payload["owner_id"] != owner:
            return None
        if payload["expires_at"] <= time.time():
            path.unlink(missing_ok=True)
            return None
        return payload
    except (OSError, ValueError, KeyError, TypeError):
        return None


def delete(token: str, owner: str) -> None:
    path = session_path(token)
    if path and load(token, owner):
        path.unlink(missing_ok=True)
