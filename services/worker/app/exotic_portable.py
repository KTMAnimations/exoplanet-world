"""Run the final EXOTIC fit in the same WebAssembly runtime on every host."""
import json
import os
from pathlib import Path
import sys

import numpy as np


def encode(value):
    if isinstance(value, np.ndarray):
        return {"__ndarray__": value.tolist(), "dtype": value.dtype.str}
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {key: encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode(item) for item in value]
    return value


def decode(value):
    if isinstance(value, dict):
        if set(value) == {"__ndarray__", "dtype"}:
            return np.asarray(value["__ndarray__"], dtype=value["dtype"])
        return {key: decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode(item) for item in value]
    return value


def runtime_directory():
    if configured := os.environ.get("EXOPLANET_WORLD_FIT_RUNTIME", os.environ.get("EXORELAY_FIT_RUNTIME")):
        candidates = [Path(configured)]
    else:
        candidates = [parent / suffix for parent in Path(__file__).resolve().parents
                      for suffix in ("public/browser", ".native/web/public/browser")]
    for path in candidates:
        if (path / "runtime.json").is_file() and (path / "python.zip").is_file():
            return path
    raise RuntimeError("The shared scientific fitting runtime is unavailable. Rebuild the application or update the local helper.")


def fit_in_portable_runtime(fit):
    import shutil
    import subprocess
    import tempfile
    node = os.environ.get("EXOPLANET_WORLD_NODE_EXECUTABLE", os.environ.get("EXORELAY_NODE_EXECUTABLE")) or shutil.which("node")
    if not node:
        raise RuntimeError("The shared scientific fitting runtime requires Node.js. Update the local helper to install its private runtime.")
    runtime = runtime_directory()
    cache = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", Path.home() / ".cache/exoplanet-world"))) / "science-runtime"
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fit-", dir=cache) as folder:
        folder = Path(folder)
        request, response = folder / "input.json", folder / "result.json"
        # Continue EXOTIC's own random stream in the shared runtime, as an
        # in-process fit would, and return the stream to this process afterwards.
        request.write_text(json.dumps(encode({"fit": {name: getattr(fit, name) for name in
            ("time", "data", "dataerr", "airmass", "prior", "bounds", "neighbors", "jd_times", "verbose")},
            "random_state": random_states()}), allow_nan=False))
        subprocess.run([node, str(Path(__file__).with_suffix(".mjs")), str(runtime), str(cache), str(request), str(response)],
                       check=True, stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr)
        if not response.is_file() or response.stat().st_size > 64 * 1024**2:
            raise RuntimeError("The shared fitting runtime did not return a valid result.")
        reply = decode(json.loads(response.read_text()))
        result = reply["fit"]
        if result.get("ns_type") != "ultranest":
            raise RuntimeError("The shared fitting runtime returned an unexpected sampler.")
        # Preserve the original caller's mutable prior, as upstream EXOTIC does.
        prior = fit.prior
        prior.clear()
        prior.update(result["prior"])
        result["prior"] = prior
        fit.__dict__.update(result)
        restore_random_states(reply["random_state"])


def random_states():
    import random
    kind, keys, position, has_gauss, cached = np.random.get_state()
    version, internal, gauss = random.getstate()
    return {"numpy": [kind, keys, int(position), int(has_gauss), float(cached)],
            "python": [version, list(internal), gauss]}


def restore_random_states(states):
    import random
    kind, keys, position, has_gauss, cached = states["numpy"]
    np.random.set_state((kind, np.asarray(keys, dtype=np.uint32), position, has_gauss, cached))
    version, internal, gauss = states["python"]
    random.setstate((version, tuple(internal), gauss))


def execute_request(request):
    """Called inside Pyodide by the Node host; the browser uses the same fitter."""
    from exotic.api.elca import lc_fitter
    from app.exotic_sampling import reproducible_sampling
    values = decode(json.loads(request))
    restore_random_states(values["random_state"])
    with reproducible_sampling():
        fit = lc_fitter(**values["fit"], mode="ns")
    return json.dumps(encode({"fit": fit.__dict__, "random_state": random_states()}))
