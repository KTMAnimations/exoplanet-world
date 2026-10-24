"""Private subprocess entrypoint; the manager owns status, limits and signals."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from .adapter import RubinError
from .experiment import Experiment
from .models import ExperimentConfig
from .storage import atomic_json, read_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("plans", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if hasattr(os, "nice"):
        os.nice(10)
    try:
        Experiment(args.directory, args.cache, args.plans).run(
            ExperimentConfig.model_validate(read_json(args.directory / "config.json")))
    except Exception as exc:
        message = str(exc) if isinstance(exc, RubinError) else "Experiment failed during processing; review the software checks before retrying"
        atomic_json(args.directory / "error.json", {"message": message, "category": type(exc).__name__})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
