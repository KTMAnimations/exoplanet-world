"""Account-bound encrypted AAVSO credentials for automatic session renewal."""
import base64
import hashlib
import json
import os
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken
from .session_storage import root


def cipher() -> Fernet:
    secret = os.environ.get("EXOPLANET_WORLD_SUBMISSION_TOKEN", os.environ.get("EXORELAY_SUBMISSION_TOKEN", ""))
    if len(secret) < 16:
        raise ValueError("Credential encryption is not configured")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("aavso-credentials:" + secret).encode()).digest()))


def path(owner):
    return root() / f"account-{UUID(str(owner))}.credentials"


def save(owner, username: str, password: str, observer_code: str):
    if not os.environ.get("EXOPLANET_WORLD_SUBMISSION_TOKEN", os.environ.get("EXORELAY_SUBMISSION_TOKEN")):
        return
    destination = path(owner)
    encrypted = cipher().encrypt(json.dumps({"owner": str(owner), "username": username, "password": password, "observer_code": observer_code}).encode())
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = destination.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with open(temporary, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            file.write(encrypted)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def load(owner):
    try:
        saved = json.loads(cipher().decrypt(path(owner).read_bytes()))
        return saved if saved["owner"] == str(owner) else None
    except (OSError, ValueError, KeyError, InvalidToken):
        return None


def delete(owner):
    path(owner).unlink(missing_ok=True)


def claim(owner, user):
    saved = load(owner)
    if saved:
        save(user, saved["username"], saved["password"], saved["observer_code"])
        if owner != user:
            delete(owner)
