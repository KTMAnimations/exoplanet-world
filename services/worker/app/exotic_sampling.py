"""One EXOTIC sampler and reproducible sampling stream for every execution host."""
from contextlib import contextmanager
from functools import wraps
import hashlib
from importlib import import_module
import importlib.metadata
import json
from pathlib import Path
import random
import sys

import numpy as np


EXOTIC_VERSION = "4.3.1"
SAMPLER_VERSION = "3.6.5"
SAMPLER_SEED = 20261021
MAX_NCALLS = 200_000


class SamplingSetupError(RuntimeError):
    pass


def require_sampler(*, portable=False):
    """Reject missing/incompatible extensions before EXOTIC can select a fallback."""
    if portable and sys.platform != "emscripten":
        if importlib.metadata.version("exotic") != EXOTIC_VERSION:
            raise SamplingSetupError(f"This scientific runtime requires EXOTIC {EXOTIC_VERSION}.")
        # Native import compatibility may use upstream's platform fallback. Its
        # fit method is replaced below; only the verified WASM UltraNest runs.
        from exotic.api import elca
        return elca
    try:
        import ultranest
        import ultranest.mlfriends
        import ultranest.stepfuncs
    except (ImportError, OSError) as error:
        raise SamplingSetupError(f"This scientific runtime requires UltraNest {SAMPLER_VERSION}.") from error
    if ultranest.__version__ != SAMPLER_VERSION or importlib.metadata.version("exotic") != EXOTIC_VERSION:
        raise SamplingSetupError(f"This scientific runtime requires EXOTIC {EXOTIC_VERSION} and UltraNest {SAMPLER_VERSION}.")
    from exotic.api import elca
    if getattr(elca, "ReactiveNestedSampler", None) is not ultranest.ReactiveNestedSampler:
        raise SamplingSetupError("EXOTIC did not load the required UltraNest sampler.")
    return elca


def fit_input_digest(fit):
    """Record the actual fit inputs so different measurements cannot appear identical."""
    digest = hashlib.sha256()
    for name in ("time", "data", "dataerr", "airmass"):
        value = np.ascontiguousarray(getattr(fit, name), dtype="<f8")
        digest.update(json.dumps([name, list(value.shape)]).encode() + b"\0" + value.tobytes())
    def numeric(value):
        return value.tolist() if isinstance(value, np.ndarray) else float(value)
    digest.update(json.dumps({"prior": fit.prior, "bounds": list(fit.bounds.items())},
                             sort_keys=True, allow_nan=False, default=numeric).encode())
    return digest.hexdigest()


def package_version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        # The browser carries pylightcurve's source archive, including its
        # original analytic model, rather than native installation metadata.
        return import_module(name).__version__


@contextmanager
def reproducible_sampling(root=None, *, portable=False):
    """Keep upstream algorithms/budgets; isolate random draws from optional work.

    Every nested fit begins with the same documented stream, independent of prior
    previews, candidate checks, or plots. Restore process RNGs and the upstream
    method on exit. The browser has one serial worker; native jobs run in their
    own child process.
    """
    elca = require_sampler(portable=portable)
    original = elca.lc_fitter.fit_nested
    records = []
    provenance = {"version": 1, "exotic": EXOTIC_VERSION,
                  "sampler": f"UltraNest {SAMPLER_VERSION}", "seed": SAMPLER_SEED,
                  "max_ncalls": MAX_NCALLS, "fits": records,
                  "libraries": {name: package_version(name) for name in
                                ("numpy", "scipy", "astropy", "photutils", "ldtk", "pylightcurve")}}

    def save():
        if root is not None:
            path = Path(root) / "sampling-protocol.json"
            path.write_text(json.dumps(provenance, indent=2, allow_nan=False))

    @wraps(original)
    def fit_nested(fit):
        if fit.max_ncalls != MAX_NCALLS:
            raise SamplingSetupError("The EXOTIC sampling budget differs from the shared scientific protocol.")
        record = {"input_sha256": fit_input_digest(fit), "parameters": list(fit.bounds), "state": "running"}
        records.append(record)
        save()
        previous = np.random.get_state(), random.getstate()
        np.random.seed(SAMPLER_SEED)
        random.seed(SAMPLER_SEED)
        try:
            if portable and sys.platform != "emscripten":
                try:
                    from .exotic_portable import fit_in_portable_runtime
                except ImportError:
                    from exotic_portable import fit_in_portable_runtime
                result = fit_in_portable_runtime(fit)
            else:
                result = original(fit)
                fit._fitting_runtime = {"runtime": "Pyodide 0.26.4" if sys.platform == "emscripten" else "Native",
                                        "libraries": provenance["libraries"]}
            if fit.ns_type != "ultranest":
                raise SamplingSetupError("EXOTIC attempted to use a different scientific sampler.")
            provenance["fitting_runtime"] = fit._fitting_runtime
            record["state"] = "succeeded"
            return result
        except BaseException:
            record["state"] = "failed"
            raise
        finally:
            np.random.set_state(previous[0])
            random.setstate(previous[1])
            save()

    elca.lc_fitter.fit_nested = fit_nested
    save()
    try:
        yield provenance
    finally:
        elca.lc_fitter.fit_nested = original
