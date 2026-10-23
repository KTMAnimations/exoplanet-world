"""Bootstrap a private Python environment, then open the local scientific workspace."""
from __future__ import annotations

import argparse
import importlib.metadata
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
from urllib.parse import urlparse
import venv
import webbrowser


def repair_ultranest(interpreter: Path) -> None:
    """Build for the interpreter's CPU, including when launched by a translated shell."""
    import shutil
    import tarfile
    import tempfile
    subprocess.run([str(interpreter), "-m", "pip", "install", "wheel", "Cython==3.3.0"], check=True)
    with tempfile.TemporaryDirectory(prefix="exoplanet-native-") as temporary:
        directory = Path(temporary)
        subprocess.run([str(interpreter), "-m", "pip", "download", "--no-deps", "--no-binary=ultranest", "--no-cache-dir",
                        "--no-build-isolation", "--dest", str(directory), "ultranest==3.6.5"], check=True)
        source = directory / "source"
        source.mkdir()
        with tarfile.open(directory / "ultranest-3.6.5.tar.gz", "r:gz") as archive:
            for member in archive.getmembers():
                relative = Path(member.name)
                if relative.is_absolute() or ".." in relative.parts or "\\" in member.name or not (member.isdir() or member.isfile()):
                    raise ValueError("Unsafe native dependency source archive")
                # Never carry a packaged binary/object or prior build directory into a CPU rebuild.
                if relative.suffix in {".so", ".pyd", ".dll", ".o", ".obj"} or "build" in relative.parts:
                    continue
                destination = source / relative
                if member.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                else:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(member) as incoming, destination.open("wb") as output:
                        shutil.copyfileobj(incoming, output)
        build_environment = dict(os.environ)
        if sys.platform == "darwin":
            import platform
            architecture = "arm64" if platform.machine() in {"arm64", "aarch64"} else "x86_64"
            build_environment["ARCHFLAGS"] = f"-arch {architecture}"
            for key in ("CFLAGS", "LDFLAGS"):
                build_environment[key] = f"{build_environment.get(key, '')} -arch {architecture}".strip()
        subprocess.run([str(interpreter), "-m", "pip", "install", "--no-cache-dir", "--no-build-isolation", "--force-reinstall", "--no-deps",
                        str(source / "ultranest-3.6.5")], check=True, env=build_environment)
    subprocess.run([str(interpreter), "-c", "import ultranest.mlfriends, ultranest.stepfuncs"], check=True)


def ensure_sampler(interpreter: Path) -> None:
    """Check upstream imports; actual nested fits always use portable UltraNest."""
    if sys.platform == "win32":
        # Upstream needs these imports on Windows; its Dynesty fitting method is
        # never executed. The shared WASM sampler needs no native C++ compiler.
        subprocess.run([str(interpreter), "-c", "from exotic.api import elca"], check=True)
        return
    native = subprocess.run([str(interpreter), "-c", "import ultranest.mlfriends, ultranest.stepfuncs"], capture_output=True)
    if native.returncode:
        print("Rebuilding UltraNest for this computer's CPU…", flush=True)
        repair_ultranest(interpreter)
    subprocess.run([str(interpreter), "-c", "from exotic.api.elca import ReactiveNestedSampler"], check=True)


def requirements_current(environment: Path, digest: str) -> bool:
    """Adopt the old helper stamp without reinstalling unchanged dependencies."""
    stamp = environment / "exoplanet-world-requirements.sha256"
    previous = stamp if stamp.is_file() else environment / "exorelay-requirements.sha256"
    if not previous.is_file() or previous.read_text() != digest:
        return False
    if previous != stamp:
        stamp.write_text(digest)
    return True


def main():
    parser = argparse.ArgumentParser(description="Run Exoplanet World on this computer")
    parser.add_argument("--server", default="https://exoplanet.world")
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-install", action="store_true", help="Use an already prepared Python environment")
    parser.add_argument("--discovery-workers", type=int, help="Concurrent discovery searches (1–32, bounded by CPU and memory)")
    parser.add_argument("--astap", help="Path to an installed ASTAP executable")
    parser.add_argument("--astap-catalog", help="Path to an installed ASTAP catalog")
    parser.add_argument("--solve-field", help="Path to an installed Astrometry.net solve-field executable")
    parser.add_argument("--astrometry-index", help="Path to Astrometry.net index files")
    args = parser.parse_args()
    if args.discovery_workers is not None:
        if not 1 <= args.discovery_workers <= 32:
            parser.error("Choose 1–32 discovery workers")
        os.environ['EXOPLANET_WORLD_LOCAL_DISCOVERY_WORKERS'] = str(args.discovery_workers)
    parsed = urlparse(args.server)
    if (parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {"", "/"} or not parsed.hostname
            or parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}):
        parser.error("--server must be an HTTPS website, or a loopback development server")
    if not 1024 <= args.port <= 65535:
        parser.error("Choose a port between 1024 and 65535")
    if sys.version_info[:2] != (3, 11):
        parser.error("The tested scientific environment requires Python 3.11. Install it, then run this launcher with Python 3.11.")
    base = Path(__file__).resolve().parent
    packaged = base.name != "local_runner" or (base.parent / "worker").is_dir()
    package = base if base.name != "local_runner" else base.parent
    if not args.no_install and os.environ.get("EXOPLANET_WORLD_LOCAL_BOOTSTRAPPED", os.environ.get("EXORELAY_LOCAL_BOOTSTRAPPED")) != "1":
        environment = package / ".venv"
        interpreter = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        requirements = package / "requirements.txt"
        if not requirements.is_file():
            parser.error("Build/download the local helper package, or install the worker requirements and use --no-install for development.")
        stamp = environment / "exoplanet-world-requirements.sha256"
        import hashlib
        digest = hashlib.sha256(requirements.read_bytes() + (package / "constraints.txt").read_bytes()).hexdigest()
        if not interpreter.is_file():
            print("Creating this helper's private Python environment…", flush=True)
            venv.EnvBuilder(with_pip=True).create(environment)
        if not requirements_current(environment, digest):
            print("Installing the pinned EXOTIC scientific environment. The first launch can take several minutes…", flush=True)
            subprocess.run([str(interpreter), "-m", "pip", "install", "-r", str(requirements)], check=True, cwd=package)
            stamp.write_text(digest)
        # Older installations may have accepted EXOTIC's Windows fallback.
        # Probe each launch, including when the dependency stamp is unchanged.
        ensure_sampler(interpreter)
        subprocess.run([str(interpreter), str(Path(__file__).resolve()), *sys.argv[1:]],
                       env={**os.environ, "EXOPLANET_WORLD_LOCAL_BOOTSTRAPPED": "1"}, check=True)
        return
    worker_root = package / "worker" if packaged else base.parent / "worker"
    if not worker_root.is_dir():
        worker_root = base.parent / "worker"
    sys.path.insert(0, str(worker_root))
    sys.path.insert(0, str(base.parent))
    if importlib.metadata.version("exotic") != "4.3.1":
        parser.error("This helper requires exotic==4.3.1; update its scientific environment.")
    default = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "exoplanet-world"
    if sys.platform == "darwin":
        default = Path.home() / "Library/Application Support/Exoplanet World"
    root = (args.data_root or default).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in ("work", "data", "cache", "private"):
        (root / name).mkdir(exist_ok=True, mode=0o700)
    os.environ.update(EXOPLANET_WORLD_LOCAL_HELPER='1', EXOPLANET_WORLD_WORK_ROOT=str(root / "work"), EXOPLANET_WORLD_DATA_ROOT=str(root / "data"),
                      EXOPLANET_WORLD_WORKER_TOKEN=secrets.token_urlsafe(32), MPLBACKEND="Agg", PYTHONDONTWRITEBYTECODE="1",
                      EXOPLANET_WORLD_CATALOG_CACHE=str(root / "cache/catalog"), LDTK_ROOT=str(root / "cache/ldtk"))
    from local_runner.portable_runtime import ensure_runtime
    ensure_runtime(args.server, root / 'cache/fitting')
    for arg, key in ((args.astap, "EXOPLANET_WORLD_ASTAP_EXE"), (args.astap_catalog, "EXOPLANET_WORLD_ASTAP_CATALOG"),
                     (args.solve_field, "EXOPLANET_WORLD_SOLVE_FIELD_EXE"), (args.astrometry_index, "EXOPLANET_WORLD_ASTROMETRY_INDEX")):
        if arg:
            os.environ[key] = str(Path(arg).expanduser().resolve())
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.bind(("127.0.0.1", args.port))
    except OSError:
        parser.error(f"Port {args.port} is already in use. Use the existing helper, or choose another --port.")
    listener.listen(128)
    from local_runner.app import create_app
    import uvicorn
    app = create_app(root, args.server, args.port)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Local workspace: {url}\nPrivate data: {root}\nKeep this helper running until processing and result sync finish.", flush=True)
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)).run(sockets=[listener])


if __name__ == "__main__":
    main()
