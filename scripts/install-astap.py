#!/usr/bin/env python3
"""One-time ASTAP dependency installation, separate from application releases.

Run as root on the ARM64 production host. Downloads official CLI/D50 assets;
never touches the deployment receiver, service configuration or runtime data.
"""
import hashlib
import os
import platform
import shutil
import struct
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path("/opt/astap")
BASE = "https://downloads.sourceforge.net/project/astap-program/"


def download(url, destination, limit):
    digest, size = hashlib.sha256(), 0
    print(f"Downloading {destination.name}", flush=True)
    with urllib.request.urlopen(url, timeout=60) as response, destination.open("xb") as output:
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise RuntimeError("Download exceeded its size limit")
            output.write(chunk)
            digest.update(chunk)
    print(f"Downloaded {size} bytes; SHA256 {digest.hexdigest()}", flush=True)


def install():
    if os.geteuid() != 0 or platform.system() != "Linux" or platform.machine() not in {"aarch64", "arm64"}:
        raise RuntimeError("Run as root on an ARM64 Linux host")
    if ROOT.exists():
        raise RuntimeError("/opt/astap already exists; inspect it rather than replacing an existing installation")
    if shutil.disk_usage(ROOT.parent).free < 4 * 1024**3:
        raise RuntimeError("At least 4 GiB free space is required for catalog download and installation")
    with tempfile.TemporaryDirectory(prefix="astap-install-", dir=ROOT.parent) as temporary:
        stage = Path(temporary)
        cli_zip, stars_zip = stage / "cli.zip", stage / "d50.zip"
        download(BASE + "linux_installer/astap_command-line_version_Linux_aarch64.zip", cli_zip, 5_000_000)
        download(BASE + "star_databases/d50_star_database.zip", stars_zip, 1_500_000_000)
        output = stage / "installed"; output.mkdir(mode=0o755)
        with zipfile.ZipFile(cli_zip) as archive:
            candidates = [member for member in archive.infolist() if Path(member.filename).name in {"astap_cli", "astap"}]
            if len(candidates) != 1 or candidates[0].file_size > 10_000_000:
                raise RuntimeError("Unexpected ASTAP executable archive")
            executable = output / "astap_cli"
            with archive.open(candidates[0]) as source, executable.open("xb") as target:
                shutil.copyfileobj(source, target)
            header = executable.read_bytes()[:20]
            if header[:4] != b"\x7fELF" or header[4:6] != b"\x02\x01" or struct.unpack("<H", header[18:20])[0] != 183:
                raise RuntimeError("Downloaded executable is not ARM64 Linux ELF")
            executable.chmod(0o755)
        count, expanded = 0, 0
        with zipfile.ZipFile(stars_zip) as archive:
            for member in archive.infolist():
                name = Path(member.filename).name
                if not name.lower().startswith("d50") or not name.lower().endswith(".1476"):
                    continue
                expanded += member.file_size
                if expanded > 2_500_000_000 or member.file_size > 100_000_000:
                    raise RuntimeError("Unexpected star catalog size")
                with archive.open(member) as source, (output / name).open("xb") as target:
                    shutil.copyfileobj(source, target)
                (output / name).chmod(0o644)
                count += 1
        if count < 1000:
            raise RuntimeError("Incomplete D50 catalog")
        (output / "INSTALLATION.txt").write_text(
            "Official ASTAP ARM64 CLI + D50 catalog\nhttps://www.hnsky.org/astap.htm\n"
            f"Catalog tiles: {count}\nCLI SHA256: {hashlib.sha256(executable.read_bytes()).hexdigest()}\n")
        (output / "INSTALLATION.txt").chmod(0o644)
        output.rename(ROOT)
        print(f"Installed ASTAP and {count} catalog tiles at {ROOT}", flush=True)


if __name__ == "__main__":
    install()
