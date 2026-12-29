#!/usr/bin/env python3
"""Run the local Roman pipeline from a source checkout."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "worker"))
    from app.roman.cli import main

    raise SystemExit(main())
