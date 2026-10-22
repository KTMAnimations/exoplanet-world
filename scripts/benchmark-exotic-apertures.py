#!/usr/bin/env python3
"""Local, offline comparison against the installed EXOTIC 4.3.1 aperture code.

Pass public/local FITS paths; this script never connects to a worker or server.
It measures photometry only, excluding downloads, alignment and transit fitting.
"""
import argparse
import ast
from importlib.metadata import version
import importlib.util
import json
import logging
from pathlib import Path
import statistics
import sys
import time

import numpy as np
from astropy.io import fits
from photutils.aperture import CircularAperture
from scipy.optimize import least_squares
from scipy.stats import mode
from exotic.plate_status import PlateStatus

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "worker"))
from app.exotic_aperture_cache import cached_aperture_kernel


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fits", type=Path, nargs="+")
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if version("exotic") != "4.3.1" or args.repeat < 1:
        parser.error("Requires EXOTIC 4.3.1 and at least one repetition")
    source = Path(importlib.util.find_spec("exotic.exotic").origin)
    names = {"mesh_box", "gaussian_psf", "fit_centroid", "aperPhot", "skybg_phot"}
    body = [node for node in ast.parse(source.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name in names]
    messages = []
    status = PlateStatus(lambda message, **kwargs: messages.append(message))
    namespace = dict(np=np, least_squares=least_squares, mode=mode, CircularAperture=CircularAperture,
                     log=logging.getLogger(__name__), plateStatus=status)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(source), "exec"), namespace)
    original = namespace["aperPhot"]
    cached = cached_aperture_kernel(original)
    cases = []
    sigma = None
    # Coordinates supplied by upstream's sample inits.json. Fit each real image
    # once with upstream centroiding; both kernels receive those same positions.
    for path in args.fits:
        pixels = np.asarray(fits.getdata(path), dtype=np.float64)
        positions = []
        for index, position in enumerate([(424, 286), (465, 183), (512, 263)]):
            fitted = namespace["fit_centroid"](pixels, position, index)
            positions.append(tuple(fitted[:2]))
            if sigma is None:
                sigma = float((fitted[3] + fitted[4]) * .5)
        cases.append((path, pixels, positions))
    if not np.isfinite(sigma) or sigma <= 0:
        raise ValueError("Cannot initialize the sample PSF grid")
    apers, annuli = np.linspace(1.5, 6, 20) * sigma, np.linspace(6, 15, 19) * sigma

    def measure(kernel):
        values = []
        for _, pixels, positions in cases:
            for index, (x, y) in enumerate(positions):
                for radius in apers:
                    for annulus in annuli:
                        values.append(kernel(pixels, index, x, y, radius, annulus))
        return np.asarray(values)

    expected = measure(original)
    actual = measure(cached)
    if actual.dtype != expected.dtype or actual.tobytes() != expected.tobytes():
        raise AssertionError("Photometry changed")
    timings = {"original": [], "cached": []}
    # Alternate order to reduce warm-cache/thermal bias. Warm-ups above aren't timed.
    for repeat in range(args.repeat):
        kernels = [("original", original), ("cached", cached)]
        for label, kernel in kernels if repeat % 2 == 0 else reversed(kernels):
            start = time.perf_counter()
            result = measure(kernel)
            timings[label].append(time.perf_counter() - start)
            if result.tobytes() != expected.tobytes():
                raise AssertionError(f"{label} changed measurements on repetition {repeat}")
    before, after = (statistics.median(timings[label]) for label in ["original", "cached"])
    report = {"exotic": version("exotic"), "numpy": version("numpy"), "photutils": version("photutils"),
              "scope": "single-process aperture/background photometry only; local machine",
              "files": [str(path) for path, _, _ in cases], "frames": len(cases), "stars": 3,
              "apertures": len(apers), "annuli": len(annuli), "trial_measurements": len(expected),
              "bit_identical_flux_and_background": True, "repetitions": args.repeat,
              "seconds": timings, "median_original_seconds": before, "median_cached_seconds": after,
              "time_saved_percent": 100 * (1 - after / before), "speed_ratio": before / after}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
