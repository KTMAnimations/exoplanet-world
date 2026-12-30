"""shared numerical policy for browser and server"""
import hashlib
import json
import sys
from importlib.metadata import version
from functools import lru_cache
from pathlib import Path


PROTOCOL = "exotic-4.3.1-full-wasm-v2"
_comparison_seed = None


@lru_cache(maxsize=1)
def _library_versions():
    #cache library versions since they never change
    return tuple((name, version(name)) for name in ("numpy", "astropy", "ccdproc"))


def calibration_runtime():
    #never reuse preview cache across engines
    return {"platform": "wasm" if sys.platform == "emscripten" else "native", **dict(_library_versions())}


def configure():
    from astropy.utils import iers
    #same pinned iers tables on both hosts
    iers.conf.auto_download = False
    iers.conf.auto_max_age = None
    iers.conf.iers_degraded_accuracy = "error"
    #select bundled iers a table explicitly
    iers.earth_orientation_table.set(bundled_earth_orientation())


@lru_cache(maxsize=1)
def bundled_earth_orientation():
    from astropy.utils import iers
    return iers.IERS_A.open(iers.IERS_A_FILE)


def seeded_registration(seed):
    """repeatable ransac order for comparisons only"""
    import astroalign
    import numpy as np
    from functools import wraps
    from types import FunctionType
    original = getattr(astroalign._ransac, "_exoplanet_original", astroalign._ransac)
    class Random:
        def __getattr__(self, name):
            return getattr(np.random, name)

        def default_rng(self, requested=None):
            return np.random.default_rng(seed if requested is None else requested)

    class Numpy:
        random = Random()

        def __getattr__(self, name):
            return getattr(np, name)

    namespace = {**original.__globals__, "_np": Numpy()}
    replacement = FunctionType(original.__code__, namespace, original.__name__, original.__defaults__, original.__closure__)
    replacement.__kwdefaults__ = original.__kwdefaults__
    wraps(original)(replacement)
    replacement._exoplanet_original = original
    astroalign._ransac = replacement
    return original


def configure_comparison():
    """control independent streams during parity checks"""
    global _comparison_seed
    import random
    _comparison_seed = 20261021
    seeded_registration(_comparison_seed)
    random.seed(_comparison_seed)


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
              "registration_seed": _comparison_seed, "libraries": libraries, "configuration_sha256": inputs}
    (Path(root) / "science-protocol.json").write_text(json.dumps(result, indent=2, allow_nan=False))
    return result
