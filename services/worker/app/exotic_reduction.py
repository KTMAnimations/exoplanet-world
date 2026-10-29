"""Native host boundary for the complete, shared WebAssembly science engine.

The server keeps its files on disk and runs this engine locally in Node. The
browser runs the same Python archive and compiled libraries on the user's CPU.
There is deliberately no native numerical fallback.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Lock
from concurrent.futures import ThreadPoolExecutor
import logging


_target_check_lock = Lock()
_target_check_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="target-check")
_target_check_task = None


class TargetCheckBusy(RuntimeError):
    pass


def reference_target_check(dataset, reference_file, target, revision):
    """Use the reduction's WASM code and libraries, never a native fitter."""
    from .reference_context import reference_context
    from .local_results import worker_digest
    from .exotic_portable import runtime_directory
    dataset = Path(dataset).resolve()
    context = reference_context(dataset, reference_file, revision)
    source = dataset / reference_file
    from astropy.io import fits
    from .lco_pixels import is_banzai
    with fits.open(source) as hdus:
        if "SCI" not in hdus or not is_banzai(hdus["SCI"].header):
            return {"reference_file": reference_file, "revision": context["revision"], "target": list(target),
                    "scope": "reference", "blocking": False, "state": "not_applicable"}
    def source_digest():
        with source.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    checksum = source_digest()
    selection = {"reference_file": reference_file, "revision": context["revision"], "target": list(target)}
    application = worker_digest()
    runtime = (runtime_directory() / "runtime.json").read_bytes()
    if json.loads(runtime).get("workerSha256") != application:
        raise RuntimeError("The scientific engine does not match this application. Rebuild or update the local helper.")
    key = hashlib.sha256(json.dumps([application, hashlib.sha256(runtime).hexdigest(), checksum, selection], sort_keys=True).encode()).hexdigest()
    cache = dataset.parent / "preview-calibration" / f"target-measurement-{key}.json"
    if cache.is_file() and not cache.is_symlink() and cache.stat().st_size <= 16384:
        try:
            cached = json.loads(cache.read_text())
            if (cached.get("blocking") is False and cached.get("revision") == revision
                    and cached.get("reference_file") == reference_file and cached.get("target") == list(target)
                    and (cached.get("state") == "not_applicable" or cached.get("measurement", {}).get("runtime") == "wasm")):
                return cached
        except (OSError, ValueError):
            pass
    def measure():
        with tempfile.TemporaryDirectory(prefix="target-measurement-") as directory:
            args, output = command({"operation": "target-check", "root": str(dataset.parent), "selection": selection}, directory)
            with (Path(directory) / "runtime.log").open("w") as log:
                try:
                    completed = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=180)
                except subprocess.TimeoutExpired as exc:
                    raise RuntimeError("The EXOTIC target measurement check timed out.") from exc
            if completed.returncode or not output.is_file() or output.stat().st_size > 16384:
                logging.getLogger(__name__).error("Target check failed: %s", (Path(directory) / "runtime.log").read_text(errors="replace")[-4000:])
                raise RuntimeError("The shared EXOTIC target measurement check is unavailable.")
            result = json.loads(output.read_text())
        if result.get("state") != "not_applicable" and result.get("measurement", {}).get("runtime") != "wasm":
            raise RuntimeError("The target check did not use the reduction’s scientific runtime.")
        if source_digest() != checksum:
            raise ValueError("The reference image changed. Reload before checking its target.")
        cache.parent.mkdir(parents=True, exist_ok=True)
        temporary = cache.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, allow_nan=False))
        temporary.replace(cache)
        return result
    # HTTP requests poll this single task instead of restarting a cold engine.
    global _target_check_task
    if not _target_check_lock.acquire(blocking=False):
        raise TargetCheckBusy("An EXOTIC target check is running")
    try:
        if _target_check_task is not None:
            previous_key, future = _target_check_task
            if not future.done():
                raise TargetCheckBusy("An EXOTIC target check is running")
            _target_check_task = None
            if previous_key == key:
                return future.result()
            # Retrieve failures for diagnostics even if the selection changed.
            if future.exception() is not None:
                logging.getLogger(__name__).warning("Previous target check failed: %s", future.exception())
        _target_check_task = (key, _target_check_executor.submit(measure))
        raise TargetCheckBusy("An EXOTIC target check is running")
    finally:
        _target_check_lock.release()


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
    elif (root / "liverpool-source.json").is_file():
        archive = root / "dataset/liverpool-provenance.json"
    elif (root / "lco-source.json").is_file():
        archive = root / "lco.zip" if (root / "lco.zip").is_file() else root / "dataset/lco-provenance.json"
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="science-prepare-") as directory:
        args, result = command({"operation": "prepare", "root": str(root), "archive": str(archive),
                                "data_root": str(data_root), "work_root": str(work_root),
                                "request": request.model_dump(mode="json")}, directory)
        # Preserve setup diagnostics just like exotic.log; a failed preparation
        # previously removed its only traceback with the temporary directory.
        log = root / "science-preparation.log"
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
