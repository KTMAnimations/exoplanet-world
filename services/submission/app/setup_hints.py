"""Which AAVSO site and equipment records matched an account's observing setups.

Hints only, kept between sign-ins so a new browser opens the matching record first
instead of reading every saved record. Each submission still loads the record
from AAVSO and verifies its current fields; a stale hint falls back to the full list.
No credentials or cookies are stored here.
"""
import json
import os
from uuid import UUID, uuid4

from .session_storage import root

MAX_HINTS = 64


def path(owner):
    return root() / f"account-{UUID(str(owner))}.setup"


def load(owner, observer_code: str) -> dict:
    try:
        saved = json.loads(path(owner).read_text())
        matches = saved["matches"]
        return matches if saved["observer_code"] == observer_code and isinstance(matches, dict) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def save(owner, observer_code: str, matches: dict) -> None:
    destination = path(owner)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = destination.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with open(temporary, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            json.dump({"observer_code": observer_code, "matches": dict(list(matches.items())[-MAX_HINTS:])}, file)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def delete(owner) -> None:
    path(owner).unlink(missing_ok=True)
