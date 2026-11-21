"""One EXOTIC sampler on every execution host, drawing from EXOTIC's own random stream."""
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

try:
    from .exotic_baseline import likelihood_baseline
except ImportError:
    from exotic_baseline import likelihood_baseline


EXOTIC_VERSION = "4.3.1"
SAMPLER_VERSION = "3.6.5"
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


def random_state_digest():
    """Fingerprint the NumPy and Python random states a fit starts from."""
    kind, keys, position, has_gauss, cached = np.random.get_state()
    digest = hashlib.sha256(json.dumps([kind, int(position), int(has_gauss), float(cached)]).encode())
    digest.update(np.ascontiguousarray(keys, dtype="<u4").tobytes())
    digest.update(json.dumps(random.getstate(), default=list).encode())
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
    """Keep upstream algorithms, budgets and randomness; record each fit's inputs.

    EXOTIC seeds NumPy itself before reducing (its "Random Seed" setting, or one
    derived from the planet name and mid-transit time). Each nested fit continues
    that stream exactly as upstream EXOTIC does; nothing here reseeds it. The
    browser and server engines fit in process. A native host's portable fit
    carries the stream into the shared runtime and back. Restore the upstream
    method on exit.
    """
    elca = require_sampler(portable=portable)
    original = elca.lc_fitter.fit_nested
    records = []
    provenance = {"version": 3, "exotic": EXOTIC_VERSION,
                  "baseline": "EXOTIC likelihood median with joint posterior standard deviation",
                  "sampler": f"UltraNest {SAMPLER_VERSION}", "seed": "EXOTIC",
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
        if "a2" in fit.bounds and np.ptp(fit.airmass) == 0:
            raise SamplingSetupError("All retained measurements have the same airmass. The extinction coefficient needs per-exposure airmasses.")
        record = {"input_sha256": fit_input_digest(fit), "random_state_sha256": random_state_digest(),
                  "parameters": list(fit.bounds), "state": "running"}
        records.append(record)
        save()
        try:
            if portable and sys.platform != "emscripten":
                try:
                    from .exotic_portable import fit_in_portable_runtime
                except ImportError:
                    from exotic_portable import fit_in_portable_runtime
                result = fit_in_portable_runtime(fit)
            else:
                with likelihood_baseline(elca, fit):
                    result = original(fit)
                fit._fitting_runtime = {"runtime": "Pyodide 0.26.4" if sys.platform == "emscripten" else "Native",
                                        "libraries": provenance["libraries"]}
            if fit.ns_type != "ultranest":
                raise SamplingSetupError("EXOTIC attempted to use a different scientific sampler.")
            # This tests the actual model that will be written to the plot and
            # report, including the baseline, against the sampler's best point.
            loglike = fit.results["maximum_likelihood"]["logl"]
            if not np.isclose(fit.chi2, -2 * loglike, rtol=1e-9, atol=1e-9):
                raise SamplingSetupError("The final light curve disagrees with EXOTIC's fitted likelihood.")
            provenance["fitting_runtime"] = fit._fitting_runtime
            record["state"] = "succeeded"
            return result
        except BaseException:
            record["state"] = "failed"
            raise
        finally:
            save()

    elca.lc_fitter.fit_nested = fit_nested
    save()
    try:
        yield provenance
    finally:
        elca.lc_fitter.fit_nested = original
