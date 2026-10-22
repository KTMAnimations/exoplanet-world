"""Native host boundary for the complete, shared WebAssembly science engine.

The server keeps its files on disk and runs this engine locally in Node. The
browser runs the same Python archive and compiled libraries on the user's CPU.
There is deliberately no native numerical fallback.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def command(request, directory):
    try:
        from .exotic_portable import runtime_directory
    except ImportError:
        from exotic_portable import runtime_directory
    node = os.environ.get("EXOPLANET_WORLD_NODE_EXECUTABLE", os.environ.get("EXORELAY_NODE_EXECUTABLE")) or shutil.which("node")
    if not node:
        raise RuntimeError("The shared scientific engine requires Node.js. Update the local helper.")
    runtime = runtime_directory()
    try:
        from .local_results import worker_digest
    except ImportError:
        from local_results import worker_digest
    if json.loads((runtime / "runtime.json").read_text()).get("workerSha256") != worker_digest():
        raise RuntimeError("The scientific engine does not match this application version. Rebuild the application or update the local helper.")
    cache = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", Path.home() / ".cache/exoplanet-world"))) / "science-runtime"
    cache.mkdir(parents=True, exist_ok=True)
    source, result = Path(directory) / "request.json", Path(directory) / "result.json"
    source.write_text(json.dumps(request, allow_nan=False))
    return [node, str(Path(__file__).with_suffix(".mjs")), str(runtime), str(cache), str(source), str(result)], result


def prepare(request, *, cancelled=None, inspection_progress=None):
    from .models import ObservationMetadata
    from .runner import wait_for_process, process_options
    data_root = Path(os.environ.get("EXOPLANET_WORLD_DATA_ROOT", os.environ.get("EXORELAY_DATA_ROOT", "/data"))).resolve()
    work_root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work"))).resolve()
    from .runner import _safe_child
    root = _safe_child(work_root, request.job_id)
    archive = _safe_child(data_root, request.archive_path)
    if (root / "microobservatory-source.json").is_file():
        archive = root / "microobservatory.zip"
    elif (root / "lco-source.json").is_file():
        archive = root / "lco.zip" if (root / "lco.zip").is_file() else root / "dataset/lco-provenance.json"
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="science-prepare-") as directory:
        args, result = command({"operation": "prepare", "root": str(root), "archive": str(archive),
                                "data_root": str(data_root), "work_root": str(work_root),
                                "request": request.model_dump(mode="json")}, directory)
        log = Path(directory) / "progress.log"
        offset = 0
        def progress():
            nonlocal offset
            if inspection_progress:
                with log.open() as source:
                    source.seek(offset)
                    while True:
                        offset = source.tell()
                        line = source.readline()
                        if not line.endswith("\n"):
                            break  # Keep a partial write for the next poll.
                        if line.startswith("SCIENCE_PREPARATION: "):
                            value = json.loads(line.removeprefix("SCIENCE_PREPARATION: "))
                            inspection_progress(value[0], value[1])
        with log.open("w") as output:
            process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                       **process_options())
            status = wait_for_process(process, 6 * 3600, cancelled, storage_path=root, tick=progress)
        progress()
        if status or not result.is_file():
            details = log.read_text(errors="replace")
            failures = [line for line in details.splitlines() if line.startswith("SCIENCE_ERROR: ")]
            raise RuntimeError(failures[-1].removeprefix("SCIENCE_ERROR: ") if failures else "The shared engine could not prepare the observation.")
        return ObservationMetadata.model_validate_json(result.read_text())


def reduce(argv=None):
    root = os.environ.get("EXOPLANET_WORLD_JOB_ROOT", os.environ.get("EXORELAY_JOB_ROOT"))
    if not root:
        raise ValueError("The scientific engine requires an observation workspace.")
    with tempfile.TemporaryDirectory(prefix="science-reduce-") as directory:
        args, _ = command({"operation": "reduce", "root": str(Path(root).resolve()),
                           "argv": list(argv or sys.argv[1:])}, directory)
        # Keep the child in the job's existing process group so cancellation
        # cannot leave an orphaned reduction running on the server.
        return subprocess.run(args, stdin=subprocess.DEVNULL).returncode
