#!/usr/bin/env python3
"""Compare read-only frame preparation with an earlier app source directory.

PYTHONPATH=services/worker python scripts/benchmark-frame-preparation.py \
    --baseline /tmp/previous-worker/app --source /path/to/image.fits
Inputs are read only; measurements and previews stay in memory.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import statistics
import time

import numpy as np

from app.calibration import read_image
from app.color_camera import identification_pixels
from app.frame_checks import image_statistics
from app.image_analysis import ImageAnalysis
from app.preview import _pixel_preview
from app.sequence_screening import measure_background_pixels


def load_baseline(root, name):
    spec = importlib.util.spec_from_file_location(f"app._baseline_{name}", root / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def measure(source, checks, preview, *, shared):
    started = time.perf_counter()
    data, header = read_image(source, calibrated=True)
    decoded = time.perf_counter()
    display = identification_pixels(data, header)
    analysis = {"analysis": ImageAnalysis(display)} if shared else {}
    report = checks(display, **analysis)
    checked = time.perf_counter()
    result = preview(display, header, max_size=512, statistics=report, **analysis)
    displayed = time.perf_counter()
    background = measure_background_pixels(data, header)
    finished = time.perf_counter()
    timings = {"decode": decoded-started, "checks": checked-decoded,
               "preview": displayed-checked, "background": finished-displayed, "total": finished-started}
    return timings, result, background


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True, action="append")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 10:
        parser.error("Use between one and ten repetitions")
    old_checks = load_baseline(args.baseline, "frame_checks")
    old_limits = load_baseline(args.baseline, "display_limits")
    old_preview = load_baseline(args.baseline, "preview")
    old_preview.image_statistics = old_checks.image_statistics
    old_preview.auto_display_limits = old_limits.auto_display_limits
    for source in args.source:
        samples = {"before": [], "after": []}
        for repeat in range(args.repeats):
            results = {}
            for name in (("before", "after") if repeat % 2 == 0 else ("after", "before")):
                result = measure(source, old_checks.image_statistics if name == "before" else image_statistics,
                                 old_preview._pixel_preview if name == "before" else _pixel_preview, shared=name == "after")
                samples[name].append(result[0])
                results[name] = result
            before, after = results["before"], results["after"]
            assert before[2] == after[2], "Background measurements changed"
            assert {k: v for k, v in before[1].items() if k != "pixels"} == {k: v for k, v in after[1].items() if k != "pixels"}, "Image statistics changed"
            import base64
            pixels = [np.frombuffer(base64.b64decode(result[1]["pixels"]["data"]), dtype="<f4") for result in (before, after)]
            np.testing.assert_allclose(*pixels, rtol=1e-7, atol=0, equal_nan=True)
        medians = {name: {key: round(statistics.median(sample[key] for sample in values), 6)
                          for key in values[0]} for name, values in samples.items()}
        print(json.dumps({"shape": [after[1]["source_width"], after[1]["source_height"]],
                          "median_seconds": medians, "speedup": round(medians["before"]["total"] / medians["after"]["total"], 3),
                          "statistics_and_background_equal": True, "overview_equal_within_float32_precision": True}), flush=True)


if __name__ == "__main__":
    main()
