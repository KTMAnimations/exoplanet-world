#!/usr/bin/env python3
"""Clean only Sonist's rebuildable Rust target, never its installed binary or data."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

TARGET = Path('/var/lib/sonist-deploy/source/target')
LOCK = Path('/var/lib/sonist-deploy/update.lock')


def cache_size(root):
    total = 0
    newest = root.stat().st_mtime
    for parent, directories, files in os.walk(root, followlinks=False):
        directories[:] = [name for name in directories if not (Path(parent) / name).is_symlink()]
        for name in files:
            file = Path(parent) / name
            stat = file.lstat()
            if not file.is_symlink():
                total += stat.st_size
                newest = max(newest, stat.st_mtime)
    return total, newest


def in_use(target):
    for name in ('cargo', 'rustc'):
        if subprocess.run(['pgrep', '-x', name], capture_output=True).returncode != 1:
            return True
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if os.readlink(proc / 'exe').startswith(str(target) + '/') or str(target) + '/' in (proc / 'maps').read_text():
                return True
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            return True
    return False


def clean(apply=False):
    if not TARGET.exists():
        return {'skipped': 'no build cache'}
    if TARGET.is_symlink() or TARGET.resolve() != TARGET:
        raise ValueError('Build cache path must not contain symlinks')
    # Same lock as the existing Sonist deployment receiver; do not race builds.
    with LOCK.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'skipped': 'deployment active'}
        if in_use(TARGET):
            return {'skipped': 'build files in use'}
        size, newest = cache_size(TARGET)
        if time.time() - newest < 3600:
            return {'skipped': 'recent build'}
        if apply:
            shutil.rmtree(TARGET)
        return {'removed' if apply else 'eligible': str(TARGET), 'bytes': size}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Delete eligible build cache (default is dry run)')
    print(json.dumps(clean(parser.parse_args().apply)))
