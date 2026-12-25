"""deployment drains work before restart"""
from pathlib import Path
import time

FLAG = ".draining"
MESSAGE = "The site is updating. Try again in a few minutes."
#ignore requests too far ahead
LIMIT = 3600


def draining(root: Path, now: float | None = None) -> bool:
    """true while receiver file names future time"""
    now = time.time() if now is None else now
    try:
        until = float((root / FLAG).read_text().strip())
    except (OSError, ValueError):
        return False
    return now < until <= now + LIMIT
