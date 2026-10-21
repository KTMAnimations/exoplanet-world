"""Maintainer rebuild, using Python 3.12, pyodide-build 0.26.4 and Emscripten 3.1.58.

Activate emsdk and set PYODIDE_ROOT to the 0.26.4 cross-build environment first.
Website builds consume the reviewed, hash-verified WASM wheels already in Git.
"""
import hashlib
import json
from pathlib import Path
import subprocess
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
        subprocess.run(["pyodide", "build", str(source), "-o", str(root)], check=True)
        record["sha256"] = hashlib.sha256((root / record["filename"]).read_bytes()).hexdigest()
(root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
