"""Numerical policy shared by browser and server reductions."""
import hashlib
import json
import sys
from importlib.metadata import version
from functools import lru_cache
from pathlib import Path


PROTOCOL = "exotic-4.3.1-full-wasm-v1"


def calibration_runtime():
    # A native preview cache must not supply pixels to a WASM reduction (or
    # vice versa). Keep old caches intact, but never reuse them across engines.
    return {"platform": "wasm" if sys.platform == "emscripten" else "native",
            **{name: version(name) for name in ("numpy", "astropy", "ccdproc")}}


def configure():
    from astropy.utils import iers
    # The same pinned IERS tables ship with both hosts. Download timing or a
    # machine's existing Astropy cache must not change the exposure timestamps.
    iers.conf.auto_download = False
    iers.conf.auto_max_age = None
    iers.conf.iers_degraded_accuracy = "error"
    # Astropy 6.0's offline IERS_Auto returns only B (historical measurements).
    # Select the bundled A table explicitly: it merges final B values with A
    # measurements/predictions and raises outside the available date range.
    iers.earth_orientation_table.set(bundled_earth_orientation())
    deterministic_registration()


@lru_cache(maxsize=1)
def bundled_earth_orientation():
    from astropy.utils import iers
    return iers.IERS_A.open(iers.IERS_A_FILE)


def deterministic_registration():
    """Give Astroalign's unchanged RANSAC algorithm a repeatable trial order.

    Astroalign 2.6 creates default_rng() without a seed. np.random.seed does
    not control that generator. Scope the adapter to its single RANSAC function
    instead of replacing NumPy's random API for the interpreter.
    """
    import astroalign
    import numpy as np
    from functools import wraps
    from types import FunctionType
    original = astroalign._ransac
    if getattr(original, "_exoplanet_deterministic", False):
        return
    class Random:
        def __getattr__(self, name):
            return getattr(np.random, name)

        def default_rng(self, seed=None):
            return np.random.default_rng(20261021 if seed is None else seed)

    class Numpy:
        random = Random()

        def __getattr__(self, name):
            return getattr(np, name)

    namespace = {**original.__globals__, "_np": Numpy()}
    replacement = FunctionType(original.__code__, namespace, original.__name__, original.__defaults__, original.__closure__)
    replacement.__kwdefaults__ = original.__kwdefaults__
    wraps(original)(replacement)
    replacement._exoplanet_deterministic = True
    astroalign._ransac = replacement


def record(root, source_sha256=None):
    from .exotic_sampling import package_version
    libraries = {name: package_version(name) for name in
                 ("numpy", "scipy", "astropy", "astropy-iers-data", "ccdproc", "photutils", "ldtk", "pylightcurve")}
    inputs = {}
    for name in ("reduction-selection.json", "inits.json"):
        path = Path(root) / name
        if path.is_file():
            inputs[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    result = {"version": 1, "protocol": PROTOCOL, "runtime": "Pyodide 0.26.4", "source_sha256": source_sha256,
              "registration_seed": 20261021, "libraries": libraries, "configuration_sha256": inputs}
    (Path(root) / "science-protocol.json").write_text(json.dumps(result, indent=2, allow_nan=False))
    return result
