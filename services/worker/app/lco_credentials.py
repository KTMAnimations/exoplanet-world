"""Private archive credentials; never exposed in chooser responses or URLs."""
import os
from pathlib import Path

ANONYMOUS_DAILY_REQUESTS = 600
AUTHENTICATED_DAILY_REQUESTS = 30_000  # Leave 20,000 calls for interactive use.


def configured():
    return bool(os.environ.get("EXOPLANET_WORLD_LCO_API_TOKEN_FILE", os.environ.get("EXORELAY_LCO_API_TOKEN_FILE", "")).strip()
                or os.environ.get("EXOPLANET_WORLD_LCO_API_TOKEN", os.environ.get("EXORELAY_LCO_API_TOKEN", "")).strip())


def headers():
    filename = os.environ.get("EXOPLANET_WORLD_LCO_API_TOKEN_FILE", os.environ.get("EXORELAY_LCO_API_TOKEN_FILE", "")).strip()
    try:
        if filename:
            with Path(filename).open() as source:
                value = source.read(4097).strip()
        else:
            value = os.environ.get("EXOPLANET_WORLD_LCO_API_TOKEN", os.environ.get("EXORELAY_LCO_API_TOKEN", "")).strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError("The configured LCO token file could not be read.") from exc
    if not value and not filename:
        return {}
    if not 8 <= len(value) <= 4096 or any(not 33 <= ord(char) <= 126 for char in value):
        raise ValueError("The configured LCO API token is invalid. Store only the token value.")
    return {"Authorization": "Token " + value}


def page_size():
    return 1000 if configured() else 100


def daily_requests():
    return AUTHENTICATED_DAILY_REQUESTS if configured() else ANONYMOUS_DAILY_REQUESTS
