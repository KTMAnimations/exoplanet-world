"""A deployment asks for running work to finish and nothing new to start, so a restart fails nobody's work."""
from pathlib import Path
import time

FLAG = ".draining"
MESSAGE = "The site is updating. Try again in a few minutes."
# A request is honoured only this far ahead, so a wrong time cannot hold work back for long.
LIMIT = 3600


def draining(root: Path, now: float | None = None) -> bool:
    """True while the deployment receiver's file in the work root names a time still ahead."""
    now = time.time() if now is None else now
    try:
        until = float((root / FLAG).read_text().strip())
    except (OSError, ValueError):
        return False
    return now < until <= now + LIMIT
