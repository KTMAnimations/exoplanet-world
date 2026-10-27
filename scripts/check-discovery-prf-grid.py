"""Reproduce dropped calibration columns in the pinned upstream PRF loader.

Uses deterministic synthetic calibration tiles, no network or survey data.
This measures grid assembly, not astronomical localization accuracy.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
import hashlib
import inspect
import json
from pathlib import Path
import re

import numpy as np
from transitDiffImage.tessprfmodel import SimpleTessPRF


def model(changed_column=None):
    seen = []

    class SyntheticCalibration(SimpleTessPRF):
        def _read_prf_calibration_file(self, path):
            row, col = map(int, re.search(r"-row(\d+)-col(\d+)\.fits$", path).groups())
            seen.append((row, col))
            yy, xx = np.indices((31, 31), dtype=float)
            # Change shape, not amplitude, so final normalization cannot erase
            # the perturbation. All tiles are positive and finite.
            center = 17 if col == changed_column else 15
            tile = np.exp(-((xx-center)**2+(yy-15)**2)/18)
            return tile, float(col), float(row), .1, .1

    prf = SyntheticCalibration(shape=(11, 11), sector=76, camera=1,
                               ccd=1, column=500, row=500)
    assert len(seen) == len(set(seen)) == 25
    return prf.supersampled_prf, seen


if __name__ == "__main__":
    baseline, seen = model()
    measurements = []
    for col in (45, 557, 1069, 1580, 2092):
        changed, _ = model(col)
        measurements.append({"perturbed_column": col,
                             "maximum_absolute_change": float(np.max(abs(changed-baseline)))})
    assert all(r["maximum_absolute_change"] == 0 for r in measurements[:4])
    assert measurements[4]["maximum_absolute_change"] > 0
    upstream = Path(inspect.getfile(SimpleTessPRF))
    print(json.dumps({"scope": __doc__, "upstream_revision": "2b13199132ce67f437b8cd9bb4eb128bd78e0d81",
                      "upstream_source_sha256": hashlib.sha256(upstream.read_bytes()).hexdigest(),
                      "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                      "unique_calibration_tiles_read": len(seen), "measurements": measurements,
                      "conclusion": "Changing any of the first four calibration columns has no effect; only the fifth column survives. No population accuracy measured."}, indent=2))
