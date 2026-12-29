#!/usr/bin/env python3
"""Re-extract a single Roman search from compatible windows of pinned products."""

import os
import sys
from pathlib import Path

if __name__ == "__main__":
    for key in (
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "BLIS_NUM_THREADS",
    ):
        os.environ.setdefault(key, "1")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "worker"))
    from app.roman.combine import main

    raise SystemExit(main())
