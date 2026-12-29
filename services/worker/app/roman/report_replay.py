"""Verify one extracted Roman evidence bundle or redraw its diagnostic figures."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def verify(directory):
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest["schema"] != "roman-evidence-v1":
        raise ValueError("Unsupported evidence schema")
    files = manifest["files"]
    required = {
        "curve.npz",
        "metadata.json",
        "report_plot.py",
        "replay.py",
        "overview.png",
    }
    if not required.issubset(files):
        raise ValueError("Missing required manifest entries")
    for name, expected in files.items():
        path = directory / name
        if path.name != name or path.is_symlink() or not path.is_file():
            raise ValueError(f"Invalid or missing file {name!r}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != expected["sha256"] or path.stat().st_size != expected["bytes"]:
            raise ValueError(f"Evidence file has changed: {name!r}")
    return files


def replay(directory, files, output, dpi):
    import numpy as np
    from report_plot import render

    meta = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))

    def load(name):
        if name not in files:
            return {}
        with np.load(directory / name, allow_pickle=False) as arrays:
            return dict(arrays)

    curve, analysis, stamps, history = (
        load(name)
        for name in ("curve.npz", "analysis.npz", "pixels.npz", "history.npz")
    )
    output.mkdir(parents=True, exist_ok=True)
    for kind in (
        "overview",
        "events",
        "residuals",
        "pixels",
        "history",
        "field",
        "ogle",
    ):
        if f"{kind}.png" in files:
            image = render(
                meta, curve, analysis, kind, stamps, history=history, dpi=dpi
            )
            with (output / f"{kind}.png").open("xb") as fp:
                fp.write(image)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Check sizes and SHA-256 hashes using Python 3.11+ only.",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=124,
        help="Output resolution, 96–600 dpi. Use 300 for print.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("replayed"),
        help="Directory for redrawn figures. Existing files are protected.",
    )
    args = parser.parse_args()
    if not 96 <= args.dpi <= 600:
        parser.error("Resolution must be between 96 and 600 dpi.")
    root = Path(__file__).resolve().parent
    try:
        files = verify(root)
        print(f"Verified {len(files)} files.")
        if not args.verify_only:
            replay(root, files, args.out, args.dpi)
            print(f"Rendered figures in {args.out}")
    except (OSError, ValueError, KeyError, ImportError) as exc:
        parser.exit(1, f"Replay stopped. {exc}\n")


if __name__ == "__main__":
    main()
