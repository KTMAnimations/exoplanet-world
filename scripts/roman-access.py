#!/usr/bin/env python3
"""Install or rotate the Roman workspace verifier in private web runtime data.

Run as the web service account. Only the randomly salted verifier is saved.
"""

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile


def provision(root: Path, password: str) -> None:
    if not password or len(password.encode("utf-16-le")) > 512:
        raise ValueError("Enter a password of 1 to 256 characters.")
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("Specify the absolute path of the web data directory.")
    directory = root / "account-settings"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("The settings directory must be a real directory.")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=131072, r=8, p=1, dklen=32, maxmem=160 * 1024**2
    )
    value = {"version": 1, "salt": salt.hex(), "digest": digest.hex()}
    with tempfile.NamedTemporaryFile("w", dir=directory, delete=False) as stream:
        path = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(path, directory / "roman-access.json")
        finally:
            path.unlink(missing_ok=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--data-root",
        type=Path,
        default=os.getenv("EXOPLANET_WORLD_DATA_ROOT"),
        help="Private, persistent web data directory",
    )
    args = cli.parse_args()
    if not args.data_root:
        cli.error("Set EXOPLANET_WORLD_DATA_ROOT or --data-root.")
    password = getpass.getpass("New workspace password: ")
    if password != getpass.getpass("Repeat password: "):
        cli.error("Passwords do not match.")
    try:
        provision(args.data_root, password)
    except ValueError as error:
        cli.error(str(error))
    print("Roman access configured. Previous grants have expired.")


if __name__ == "__main__":
    main()
