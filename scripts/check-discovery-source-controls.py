"""Bounded on-target injections into two real cutouts; not population calibration.

Usage: python scripts/check-discovery-source-controls.py INPUT_DIRECTORY
INPUT_DIRECTORY contains pixel-inputs.json and localization.json from the blind
source diagnostic. FITS files must match the recorded SHA256 values.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
import hashlib
import json
from pathlib import Path
import sys
import time

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/worker"))
from app.discovery.source_attribution import centroid, localize, evaluate_source_attribution
from app.discovery.science import candidate_mask, phase
from app.discovery.reports import json_numbers


def run(folder):
    inputs = json.loads((folder / "pixel-inputs.json").read_text())
    timing = json.loads((folder / "localization.json").read_text())
    rows = []
    start = time.monotonic()
    for item in inputs:
        path = Path(item["path"])
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
        original = next(r["candidate"] for r in timing["results"] if r["tic"] == item["tic"])
        with fits.open(path, memmap=False) as hdus:
            assert str(hdus[0].header["TICID"]) == item["tic"]
            assert hdus[1].header["TIMESYS"] == "TDB"
            table, header = hdus[1].data, hdus[1].header
            t = np.asarray(table["TIME"], float) + header["BJDREFI"] + header.get("BJDREFF", 0) - 2457000
            cube = np.asarray(table["FLUX"], float)
            valid = (table["QUALITY"] == 0) & np.isfinite(t) & np.all(np.isfinite(cube), axis=(1, 2))
            target = np.array(WCS(hdus[2].header).world_to_pixel_values(hdus[0].header["RA_OBJ"], hdus[0].header["DEC_OBJ"]))
        finite = np.isfinite(t)
        t, cube, valid = t[finite], cube[finite], valid[finite]
        valid &= ~candidate_mask(t, [original], padding=2)
        yy, xx = np.indices(cube.shape[1:])
        # Deliberately explicit toy PSF, not a calibrated TESS PRF. Amplitudes
        # are electrons/s, not planet depths or stellar fractional dimming.
        psf = np.exp(-((xx-target[0])**2 + (yy-target[1])**2)/(2*.8**2))
        psf /= psf.sum()
        for shift in (.25, .65):
            candidate = {**original, "epoch_btjd": original["epoch_btjd"] + shift*original["period_days"]}
            transit = abs(phase(t, candidate["period_days"], candidate["epoch_btjd"])) < candidate["duration_hours"]/24*.4
            for amplitude in (0., 500., 2000.):
                injected = cube.copy()
                injected[transit] -= amplitude*psf
                try:
                    summary = localize(t, injected, valid, candidate)
                    assessment = evaluate_source_attribution(summary, target, [])
                    row = {"centroid": summary["centroid"], "offset_pixels": float(np.linalg.norm(summary["centroid"]-target)) if summary["centroid"] is not None else None,
                           "event_count": summary["event_count"], "difference_strength": summary["difference_strength"],
                           "phase_control_tail_fraction": summary["phase_control_tail_fraction"],
                           "assessment": assessment}
                except ValueError as error:
                    row = {"error": str(error)}
                rows.append({"tic": item["tic"], "input_sha256": item["sha256"], "phase_shift": shift,
                             "amplitude_electrons_per_second": amplitude, "target_pixel": target,
                             "noiseless_estimator_offset_pixels": float(np.linalg.norm(centroid(psf)-target)), **row})
    return json_numbers({"scope": __doc__, "limitations": "Selected two known failures; toy static Gaussian PSF; no planet-population accuracy or calibrated false rejection estimate. Original events masked. Zero-amplitude rows are paired controls. No threshold tuning.",
                         "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                         "source_code_sha256": hashlib.sha256(Path('services/worker/app/discovery/source_attribution.py').read_bytes()).hexdigest(),
                         "elapsed_seconds": time.monotonic()-start, "results": rows})


if __name__ == "__main__":
    print(json.dumps(run(Path(sys.argv[1])), indent=2))
