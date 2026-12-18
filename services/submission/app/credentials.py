"""Account-bound encrypted AAVSO credentials for automatic session renewal."""
import base64
import hashlib
import json
import os
import time
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken
from .session_storage import root

# A remembered login also keeps AAVSO's cookies, so renewing it signs in from a
# browser AAVSO already knows instead of a new device that needs a fresh code.
DEVICE_SECONDS = 30 * 24 * 60 * 60


def cipher() -> Fernet:
    secret = os.environ.get("EXOPLANET_WORLD_SUBMISSION_TOKEN", os.environ.get("EXORELAY_SUBMISSION_TOKEN", ""))
    if len(secret) < 16:
        raise ValueError("Credential encryption is not configured")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("aavso-credentials:" + secret).encode()).digest()))


def path(owner):
    return root() / f"account-{UUID(str(owner))}.credentials"


def device_path(owner):
    return root() / f"account-{UUID(str(owner))}.device"


def _write(destination, value: dict) -> None:
    encrypted = cipher().encrypt(json.dumps(value).encode())
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = destination.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with open(temporary, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            file.write(encrypted)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def save(owner, username: str, password: str, observer_code: str):
    if not os.environ.get("EXOPLANET_WORLD_SUBMISSION_TOKEN", os.environ.get("EXORELAY_SUBMISSION_TOKEN")):
        return
    _write(path(owner), {"owner": str(owner), "username": username, "password": password, "observer_code": observer_code})


def load(owner):
    try:
        saved = json.loads(cipher().decrypt(path(owner).read_bytes()))
        return saved if saved["owner"] == str(owner) else None
    except (OSError, ValueError, KeyError, InvalidToken):
        return None


def save_device(owner, storage_state: dict, observer_identity: dict | None = None) -> None:
    """Keep AAVSO's cookies only for a login the user chose to remember.

    `observer_identity` is the observer-code lookup tied to a digest of AAVSO's API token.
    A renewed login repeats the lookup unless its live token has the same digest."""
    saved = load(owner)
    if not saved:
        return
    _write(device_path(owner), {"owner": str(owner), "username": saved["username"].strip().lower(),
                                "saved_at": time.time(), "storage_state": storage_state,
                                **({"observer_identity": observer_identity} if observer_identity else {})})


def _device(owner, username: str):
    try:
        saved = json.loads(cipher().decrypt(device_path(owner).read_bytes()))
        if (saved["owner"] != str(owner) or saved["username"] != username.strip().lower()
                or not 0 <= time.time() - saved["saved_at"] <= DEVICE_SECONDS or not isinstance(saved["storage_state"], dict)):
            return None
        return saved
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidToken):
        return None


def load_device(owner, username: str):
    saved = _device(owner, username)
    return saved["storage_state"] if saved else None


def load_identity(owner, username: str) -> dict | None:
    saved = _device(owner, username)
    identity = saved.get("observer_identity") if saved else None
    return identity if isinstance(identity, dict) else None


def delete(owner):
    path(owner).unlink(missing_ok=True)
    device_path(owner).unlink(missing_ok=True)


def claim(owner, user):
    saved = load(owner)
    if saved:
        device = load_device(owner, saved["username"])
        identity = load_identity(owner, saved["username"])
        save(user, saved["username"], saved["password"], saved["observer_code"])
        if device is not None:
            save_device(user, device, identity)
        if owner != user:
            delete(owner)
