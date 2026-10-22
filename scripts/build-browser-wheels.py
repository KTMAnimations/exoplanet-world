"""Maintainer rebuild, using Python 3.12, pyodide-build 0.26.4 and Emscripten 3.1.58.

Activate emsdk and set PYODIDE_ROOT to the 0.26.4 cross-build environment first.
Website builds consume the reviewed, hash-verified WASM wheels already in Git.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from urllib.request import urlopen

root = Path(__file__).resolve().parent.parent / "services/browser_runner/wheels"
manifest = json.loads((root / "manifest.json").read_text())
with tempfile.TemporaryDirectory(prefix="exoplanet-wasm-build-") as temporary:
    for record in manifest["wheels"]:
        source = Path(temporary) / record["sourceUrl"].rsplit("/", 1)[-1]
        with urlopen(record["sourceUrl"]) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != record["sourceSha256"]:
            raise ValueError("Upstream source checksum mismatch")
        source.write_bytes(data)
        extracted = Path(temporary) / record["filename"].split("-")[0]
        extracted.mkdir()
        with tarfile.open(source) as archive:
            archive.extractall(extracted, filter="data")
        project = next(path for path in extracted.iterdir() if path.is_dir())
        environment = dict(os.environ)
        if settings := record.get("build"):
            # UltraNest's legacy setup catches an unavailable NumPy import in
            # the cross interpreter. Supply the target headers explicitly;
            # none of its scientific Python/Cython source is changed.
            (project / "pyproject.toml").write_text(
                '[build-system]\nrequires = ' + json.dumps(settings["requires"]) +
                '\nbuild-backend = "setuptools.build_meta"\n')
            if settings.get("numpyHeaders"):
                header = next(Path(environment["PYODIDE_ROOT"]).rglob("numpy/core/include/numpy/arrayobject.h"))
                environment["CFLAGS"] = f'{environment.get("CFLAGS", "")} -I{header.parent.parent}'.strip()
        subprocess.run(["pyodide", "build", str(project), "-o", str(root)], check=True, env=environment)
        record["sha256"] = hashlib.sha256((root / record["filename"]).read_bytes()).hexdigest()
(root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
