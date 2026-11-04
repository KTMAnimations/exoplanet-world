"""Verify the downloadable distribution rather than relying on the source tree."""
from pathlib import Path
import zipfile

root = Path(__file__).resolve().parents[1]
with zipfile.ZipFile(root / "public/downloads/exoplanet-world-local.zip") as archive:
    prefix = "exoplanet-world-local/"
    names = set(archive.namelist())
    for required in ("launch.py", "run-local.command", "run-local.bat", "LICENSE", "THIRD_PARTY_NOTICES.md",
                     "local_runner/app.py", "local_runner/moons.py", "local_runner/moons_worker.py",
                     "local_runner/asteroids.py", "local_runner/asteroids_worker.py", "worker/app/asteroids/browser_pixels.py",
                     "worker/app/moons/engine.py", "worker/app/moons/vendor/pandoramoon/LICENSE.txt",
                     "local_runner/static/workspace.js", "local_runner/static/workspace.css",
                     "local_runner/static/index.html", "worker/app/lco-instruments.json", "worker/app/exotic_process.py",
                     "worker/app/local_results.py", "worker/app/discovery/covariance/pipeline.py",
                     "worker/app/discovery/covariance/frozen_policy.json",
                     "requirements.txt", "constraints.txt"):
        assert prefix + required in names, required
    for name in names:
        relative = name.removeprefix(prefix)
        assert name.startswith(prefix) and not any(part in {"..", ".env", ".venv", "runtime", "__pycache__"} for part in Path(relative).parts)
        assert not Path(name).name.startswith(".env"), name
        if name.endswith(".py"):
            compile(archive.read(name), name, "exec")
    for file in (root / "services/worker/app").iterdir():
        if file.is_file() and file.suffix in {".py", ".json"}:
            assert archive.read(prefix + "worker/app/" + file.name) == file.read_bytes(), file.name
    for directory, packaged in (("services/worker/app/moons", "worker/app/moons"), ("services/local_runner", "local_runner")):
        for file in (root / directory).rglob("*.py"):
            if "__pycache__" not in file.parts:
                assert archive.read(prefix + packaged + "/" + file.relative_to(root / directory).as_posix()) == file.read_bytes(), str(file)
    javascript = archive.read(prefix + "local_runner/static/workspace.js").decode()
    assert "celerite2==0.3.2" in archive.read(prefix + "worker/requirements.txt").decode()
    assert "celerite2==0.3.2" in archive.read(prefix + "constraints.txt").decode()
    assert "Choose your stars" in javascript and "Start EXOTIC" in javascript
    assert "Connect this computer" in javascript and "Delete local files" in javascript
    assert 'Start Exomoons' in javascript and 'Pause Exomoons' in javascript
print("Local helper package includes the current worker, shared star-selection UI and license notices; no runtime/environment files.")
