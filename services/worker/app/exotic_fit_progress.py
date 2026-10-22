"""Report completed native EXOTIC candidate fits without changing their work."""
from functools import wraps
import json
import os
from pathlib import Path
import sys
import time

NAME = "photometry-progress.json"


def read_progress(root):
    try:
        value = json.loads((root / NAME).read_text())
        done, total = value["completed"], value["total"]
        if (value.get("version") == 1 and type(done) is int and type(total) is int
                and 0 <= done <= total <= 1_000_000 and total > 0):
            return done, total
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def reporting_candidates(original, observer=None):
    completed, total, last_write = 0, None, float("-inf")
    root = Path(value) if (value := os.environ.get("EXOPLANET_WORLD_JOB_ROOT", os.environ.get("EXORELAY_JOB_ROOT"))) else None

    def publish():
        nonlocal last_write
        now = time.monotonic()
        if root is None or total is None or (completed != total and now - last_write < 1):
            return
        last_write = now
        temporary = root / (NAME + ".tmp")
        try:
            temporary.write_text(json.dumps({"version": 1, "completed": completed, "total": total}))
            temporary.replace(root / NAME)
            if observer is not None:
                observer(completed, total)
        except OSError:
            pass  # Status I/O must not replace a native fitting result/error.

    @wraps(original)
    def fit(*args, **kwargs):
        nonlocal completed, total
        if total is None:
            # Read the actual pinned CLI's grid after initialization has omitted
            # unusable comparisons. No assumptions about a fixed star count.
            caller = sys._getframe(1)
            context = {key: caller.f_locals.get(key, caller.f_globals.get(key))
                       for key in ("apers", "annuli", "exotic_infoDict")}
            if all(value is not None for value in context.values()):
                stars = len(context["exotic_infoDict"]["comp_stars"])
                total = stars + len(context["apers"]) * len(context["annuli"]) * (stars + 1)
                publish()
        try:
            return original(*args, **kwargs)
        finally:
            if total is not None:
                completed += 1
                publish()
    return fit
