#!/usr/bin/env python3
"""Download the three public, hash-pinned profiling inputs to scratch storage.

Usage: python prepare-inputs.py /absolute/new/scratch-directory
This does not contact the application or modify a discovery queue.
"""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import urllib.request

fixtures = Path(__file__).resolve().parent
destination = Path(sys.argv[1]).resolve()
destination.mkdir(parents=True, exist_ok=True)
for tic in ('231663901', '261136679', '259377017'):
    metadata = json.loads((fixtures / f'{tic}-inputs.json').read_text())
    path = destination / f'{tic}.fits'
    if not path.exists():
        with urllib.request.urlopen(metadata['download_url'], timeout=40) as response:
            data = response.read(24 * 1024**2 + 1)
        if len(data) > 24 * 1024**2:
            raise RuntimeError('Unexpectedly large public input')
        if hashlib.sha256(data).hexdigest() != metadata['sha256']:
            raise RuntimeError('Archive input changed; stop rather than changing the experiment')
        path.write_bytes(data)
    if hashlib.sha256(path.read_bytes()).hexdigest() != metadata['sha256']:
        raise RuntimeError(f'Existing input hash mismatch: {path}')
    shutil.copy2(fixtures / f'{tic}-inputs.json', destination / f'{tic}-inputs.json')
    print(tic, path.stat().st_size, 'bytes; hash verified')
shutil.copy2(fixtures / 'stellar-reference.json', destination / 'stellar-reference.json')
