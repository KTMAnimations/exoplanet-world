"""Bundle hash-pinned upstream sources and our browser adapter, never user data."""
import hashlib
import io
import json
from pathlib import Path
import tarfile
from urllib.request import urlopen
import zipfile

import browser_discovery_sources
import browser_moons_sources

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "services/browser_runner"
CACHE = ROOT / ".browser-build/downloads"
CACHE.mkdir(parents=True, exist_ok=True)
files = {}
for record in json.loads((SOURCE / "dependencies.lock.json").read_text()):
    cached = CACHE / record["filename"]
    if not cached.is_file() or hashlib.sha256(cached.read_bytes()).hexdigest() != record["sha256"]:
        with urlopen(record["url"], timeout=90) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != record["sha256"]:
            raise ValueError(f"Checksum mismatch: {record['name']}")
        cached.write_bytes(data)
    data = cached.read_bytes()
    if record["filename"].endswith(".whl"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files.update({name: archive.read(name) for name in archive.namelist() if not name.endswith("/")})
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            for member in archive.getmembers():
                if member.isfile():
                    relative = Path(*Path(member.name).parts[1:]).as_posix()
                    if relative.startswith("src/"):
                        relative = relative[4:]
                    if any(part.upper().startswith(("LICENSE", "COPYING", "NOTICE")) for part in Path(relative).parts):
                        files[f"licenses/{record['name']}/{relative}"] = archive.extractfile(member).read()
                    elif relative.endswith(".py") or relative.startswith("pylightcurve/"):
                        files[relative] = archive.extractfile(member).read()

# pylightcurve's top-level import eagerly downloads unrelated catalogues and
# pickle databases. EXOTIC only uses its analytic transit/integration functions.
# Preserve those upstream bodies verbatim; don't initialize unused catalogues.
files["pylightcurve/__init__.py"] = b'__version__ = "4.0.4"\n'
name = "pylightcurve/models/exoplanet_lc.py"
files[name] = files[name].replace(b"from pylightcurve.__databases__ import plc_data", b"# Browser: analytic transit functions do not use catalogue databases.")
# Barycorrpy's normal __init__ imports its networked sample scripts and tests.
files["barycorrpy/__init__.py"] = b'__version__ = "0.4.4"\n'
# Discovery needs the original LightCurve/flatten implementation, without the
# package initializer importing its unrelated S3, notebook and search clients.
# The class and numerical method bodies remain the hash-pinned upstream source.
files["lightkurve/__init__.py"] = b'''import os
__version__ = "2.5.1"
PACKAGEDIR = os.path.dirname(__file__)
MPLSTYLE = os.path.join(PACKAGEDIR, "data", "lightkurve.mplstyle")
from .lightcurve import LightCurve, TessLightCurve, KeplerLightCurve, FoldedLightCurve
'''
# Barycorrpy bypasses Astropy's auto_download=False during import. Use the
# version-pinned table already shipped in this bundle on BOTH execution hosts.
# Check the upstream statements so a dependency update cannot silently restore
# the network request or its conflicting age policy.
name = "barycorrpy/PINT_erfautils.py"
for before, after in (
    (b"iers_b_file = download_file(IERS_B_URL, cache=True)",
     b"from astropy.utils.iers import IERS_B_FILE\niers_b_file = IERS_B_FILE"),
    (b"conf.auto_max_age=15", b"conf.auto_max_age=None"),
    # Barycorrpy only needs its own IERS-B interpolation table; keep Astropy's
    # global cache independent of that private historical interpolation table.
    (b"IERS.iers_table = iers_b", b"# Keep Astropy's default combined IERS-A/B table for UT1."),
    (b"iers_tab = IERS.iers_table", b"iers_tab = iers_b"),
):
    if files[name].count(before) != 1:
        raise ValueError("Review Barycorrpy's bundled IERS table adapter")
    files[name] = files[name].replace(before, after)
# Suppress Gaia's unrelated startup notification request, which uses native
# sockets. Comparison catalogue queries use the shared bounded requests client.
name = "astroquery/gaia/core.py"
files[name] = files[name].replace(b"Gaia = GaiaClass()", b"Gaia = GaiaClass(show_server_messages=False)")
# Evaluate LDTk's original NumPy functions directly. Numba only accelerates these
# bodies, and cannot compile native machine code in a browser.
for name in list(files):
    if name.startswith("ldtk/") and name.endswith(".py"):
        files[name] = files[name].replace(b"from numba import njit", b"from browser_support import njit")

for name in ("engine.py", "browser_support.py", "browser_storage.py", "discovery_engine.py"):
    files[name] = (SOURCE / name).read_bytes()
for path in sorted([*(ROOT / "services/worker/app").glob("*.py"), *(ROOT / "services/worker/app").glob("*.mjs")]):
    files[f"app/{path.name}"] = path.read_bytes()
discovery_sources = browser_discovery_sources.discovery_sources(ROOT / "services/worker/app/discovery")
for name, content in discovery_sources.items():
    files[f"app/discovery/{name}"] = content
moons_sources, moons_sha256 = browser_moons_sources.sources(ROOT / "services/worker/app/moons")
for name, content in moons_sources.items():
    files[f"app/moons/{name}"] = content
for name in ("lco-instruments.json", "lco-filters.json", "planet-parameter-fields.json"):
    files[f"app/{name}"] = (ROOT / "services/worker/app" / name).read_bytes()
wheel_lock = json.loads((SOURCE / "wheels/manifest.json").read_text())
if {item["filename"] for item in wheel_lock["wheels"]} != {path.name for path in (SOURCE / "wheels").glob("*.whl")}:
    raise ValueError("The WebAssembly wheel inventory does not match its manifest")
for record in wheel_lock["wheels"]:
    wheel = SOURCE / "wheels" / record["filename"]
    if hashlib.sha256(wheel.read_bytes()).hexdigest() != record["sha256"]:
        raise ValueError(f"WebAssembly wheel checksum mismatch: {wheel.name}")
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            if name.endswith("/"):
                continue
            data = archive.read(name)
            if name.endswith(".so") and data[:4] != b"\0asm":
                raise ValueError("A browser extension contains native machine code")
            files[name] = data
    # Include upstream source licensing even when a wheel omits its license file.
    source = CACHE / record["sourceUrl"].rsplit("/", 1)[-1]
    if not source.is_file():
        with urlopen(record["sourceUrl"], timeout=90) as response:
            source.write_bytes(response.read())
    if hashlib.sha256(source.read_bytes()).hexdigest() != record["sourceSha256"]:
        raise ValueError("Compiled dependency source checksum mismatch")
    with tarfile.open(source, "r:gz") as archive:
        for member in archive.getmembers():
            if member.isfile() and any(part.upper().startswith(("LICENSE", "COPYING", "NOTICE")) for part in Path(member.name).parts):
                files[f"licenses/{wheel.name.split('-')[0]}/{Path(member.name).name}"] = archive.extractfile(member).read()
files["licenses/exoplanet-world/LICENSE"] = (ROOT / "LICENSE").read_bytes()
files["licenses/exoplanet-world/THIRD_PARTY_NOTICES.md"] = (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes()

worker_digest = hashlib.sha256()
for path in sorted([*(ROOT / "services/worker/app").glob("*.py"), *(ROOT / "services/worker/app").glob("*.mjs"),
                    *(ROOT / "services/worker/app" / name for name in ("lco-instruments.json", "lco-filters.json", "planet-parameter-fields.json"))]):
    worker_digest.update(path.name.encode() + b"\0" + path.read_bytes())

# Upstream wheels include large test FITS files and example notebooks. These
# aren't runtime resources; omit them while preserving scientific reference data
# (including barycorrpy's Hipparcos catalogue) and all collected license notices.
for name in list(files):
    if not name.startswith("licenses/") and set(name.split("/")) & {"test", "tests", "examples", "docs"}:
        del files[name]

destination = ROOT / "public/browser/python.zip"
destination.parent.mkdir(parents=True, exist_ok=True)

def write_bundle(path, members):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(members.items()):
            if name.startswith("/") or ".." in name.split("/") or "__pycache__" in name:
                raise ValueError("Unsafe runtime member")
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            # Stronger lossless compression keeps the native release within
            # its reviewed upload limit; every unpacked scientific byte stays identical.
            archive.writestr(entry, data, compresslevel=9)

write_bundle(destination, files)
# Contributions use the original transit search, not the EXOTIC reduction
# engine or its reference catalogues. Keep the unchanged numerical sources
# and their licenses in a separate small first-visit download.
discovery_files = {name: data for name, data in files.items()
                   if name.startswith(("app/discovery/", "lightkurve/", "tqdm/", "licenses/"))
                   or name in {"app/__init__.py", "discovery_engine.py"}}
discovery_destination = destination.with_name("discovery-python.zip")
write_bundle(discovery_destination, discovery_files)
moons_files = {name: data for name,data in files.items() if name.startswith("app/moons/") or name == "app/__init__.py"}
for name in ("licenses/exoplanet-world/LICENSE", "licenses/exoplanet-world/THIRD_PARTY_NOTICES.md"):
    moons_files[name] = files[name]
asteroid_source = (ROOT / "services/worker/app/asteroids/orbits.py").read_bytes()
asteroid_destination = destination.with_name("asteroids-python.zip")
asteroid_files = {"asteroid_orbits.py": asteroid_source, "LICENSE": (ROOT / "LICENSE").read_bytes(), "app/__init__.py": b""}
for name in ("__init__.py", "archive.py", "fields.py", "storage.py", "pixels.py", "known.py", "linker.py", "images.py", "browser_pixels.py", "manual_pixels.py"):
    asteroid_files[f"app/asteroids/{name}"] = (ROOT / "services/worker/app/asteroids" / name).read_bytes()
for name in ("__init__.py", "storage.py"):
    asteroid_files[f"app/rubin/{name}"] = (ROOT / "services/worker/app/rubin" / name).read_bytes()
write_bundle(asteroid_destination, asteroid_files)
moons_destination = destination.with_name("moons-python.zip")
write_bundle(moons_destination, moons_files)
(destination.parent / "runtime.json").write_text(json.dumps({
    "version": 1, "pyodide": "0.26.4", "exotic": "4.3.1", "sampler": "ultranest 3.6.5",
    "workerSha256": worker_digest.hexdigest(),
    "pythonSha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
    "pythonBytes": destination.stat().st_size,
    "discoveryPythonSha256": hashlib.sha256(discovery_destination.read_bytes()).hexdigest(),
    "dependencies": json.loads((SOURCE / "dependencies.lock.json").read_text()),
    "compiledDependencies": wheel_lock,
    "discoverySourceSha256": browser_discovery_sources.source_sha256(discovery_sources),
    "asteroidsPythonSha256": hashlib.sha256(asteroid_destination.read_bytes()).hexdigest(),
    "asteroidsSourceSha256": hashlib.sha256(asteroid_source).hexdigest(),
    "moonsPythonSha256": hashlib.sha256(moons_destination.read_bytes()).hexdigest(),
    "moonsSourceSha256": moons_sha256,
}, indent=2) + "\n")
print(f"Browser Python bundle: {destination.stat().st_size:,} bytes")
print(f"Discovery Python bundle: {discovery_destination.stat().st_size:,} bytes")
print(f"Moons Python bundle: {moons_destination.stat().st_size:,} bytes")
