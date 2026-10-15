#!/usr/bin/env python3
"""Validate and optionally install explicitly selected all-sky Astrometry indexes.

This one-time operator tool does not install packages, download data, configure
services, or touch runtime observations. See docs/plate-solving.md for selection
and provenance. Validation is read-only unless --install is explicitly supplied.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import tempfile


def index_names(scales: list[int]) -> set[str]:
    names = set()
    for scale in scales:
        if 4107 <= scale <= 4119:
            names.add(f"index-{scale}.fits")
        elif 5200 <= scale <= 5206:
            # The Gaia/Tycho-2 LIGHT series uses 48 sky tiles at EVERY
            # supported scale, including 5205/5206 (unlike the 4200 series).
            names.update(f"index-{scale}-{tile:02d}.fits" for tile in range(48))
        elif 4200 <= scale <= 4204:
            names.update(f"index-{scale}-{tile:02d}.fits" for tile in range(48))
        elif 4205 <= scale <= 4207:
            names.update(f"index-{scale}-{tile:02d}.fits" for tile in range(12))
        elif 4208 <= scale <= 4219:
            names.add(f"index-{scale}.fits")
        else:
            raise ValueError("Supported scales are 4107 through 4119, 4200 through 4219, and 5200 through 5206")
    return names


def checksums(manifest: Path) -> dict[str, str]:
    if manifest.stat().st_size > 100_000:
        raise ValueError("SHA256 manifest is unexpectedly large")
    result = {}
    for line in manifest.read_text().splitlines():
        match = re.fullmatch(r"([a-fA-F0-9]{64}) [ *](index-(?:41|42|52)\d\d(?:-\d\d)?\.fits)", line)
        if not match or match[2] in result:
            raise ValueError("Manifest must contain unique sha256sum-format index filenames without paths")
        result[match[2]] = match[1].lower()
    return result


def digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def validate(source: Path, manifest: Path, scales: list[int]) -> tuple[dict[str, str], int]:
    expected = index_names(scales)
    digests = checksums(manifest)
    missing = sorted(expected - digests.keys())
    if missing:
        raise ValueError(f"Incomplete all-sky SHA256 manifest: missing {len(missing)} files, including {missing[0]}")
    selected, size = {}, 0
    for name in sorted(expected):
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Index must be a regular file, not a symlink: {name}")
        length = path.stat().st_size
        with path.open("rb") as handle:
            header = handle.read(80)
        if length < 2880 or length % 2880 or not header.startswith(b"SIMPLE  =                    T"):
            raise ValueError(f"Index is not a complete FITS file: {name}")
        digest = digest_file(path)
        if digest != digests[name]:
            raise ValueError(f"SHA256 mismatch: {name}")
        selected[name] = digest
        size += length
    return selected, size


def install(source: Path, destination: Path, selected: dict[str, str], size: int, scales: list[int]) -> None:
    if os.geteuid() != 0 or platform.system() != "Linux" or platform.machine() not in {"aarch64", "arm64"}:
        raise ValueError("Installation requires root on ARM64 Linux; omit --install for read-only validation")
    if not destination.is_absolute() or destination != destination.resolve():
        raise ValueError("Destination must be an absolute path with no symlink components")
    if destination.exists() or destination.is_symlink():
        raise ValueError("Destination already exists; inspect it rather than replacing installed indexes")
    parent = destination.parent
    ancestor = parent
    while not ancestor.exists():
        ancestor = ancestor.parent
    if shutil.disk_usage(ancestor).free < size + 1024**3:
        raise ValueError("Insufficient free space: indexes plus 1 GiB headroom are required")
    parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="astrometry-install-", dir=parent) as temporary:
        output = Path(temporary) / "data"
        output.mkdir(mode=0o755)
        for name, digest in selected.items():
            target = output / name
            # Recheck the copy, guarding against corruption or source changes
            # between the read-only validation and privileged installation.
            with (source / name).open("rb") as original, target.open("xb") as copied:
                shutil.copyfileobj(original, copied, length=1024 * 1024)
            if digest_file(target) != digest:
                raise ValueError(f"Copied index failed SHA256 verification: {name}")
            target.chmod(0o644)
        record = output / "INSTALLATION.json"
        series = "+".join(str(series) for series in sorted({scale // 100 * 100 for scale in scales}))
        record.write_text(json.dumps({"series": series, "scales": sorted(set(scales)),
                                      "sha256": selected}, indent=2) + "\n")
        record.chmod(0o644)
        output.rename(destination)
    print(f"Installed {len(selected)} index files at {destination}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Reviewed directory containing downloaded index files")
    parser.add_argument("--sha256", type=Path, required=True, help="Reviewed sha256sum manifest with bare filenames")
    parser.add_argument("--scales", type=int, nargs="+", required=True,
                        help="Explicit scale IDs: 4107–4119, 4200–4219, or 5200–5206; include every required sky tile")
    parser.add_argument("--destination", type=Path, default=Path("/opt/astrometry/data"))
    parser.add_argument("--install", action="store_true", help="Install once; without this flag only validate")
    args = parser.parse_args()
    try:
        selected, size = validate(args.source, args.sha256, args.scales)
        print(f"Validated {len(selected)} all-sky index files ({size / 1024**3:.2f} GiB), scales {sorted(set(args.scales))}")
        print("Scale choice and solve accuracy still require representative-frame validation; this checks packaging and hashes.")
        if args.install:
            install(args.source, args.destination, selected, size, args.scales)
    except (OSError, UnicodeError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
