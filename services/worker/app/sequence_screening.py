"""Read-only sequence background checks inspired by TransitLab's robust scan.

Compare only matching detector/filter/exposure groups. This is advisory image
screening, not cloud detection or a scientific validity score.
"""
import json
from pathlib import Path

import numpy as np
from astropy.io import fits

VERSION = 1


def measure_background(file: Path) -> dict:
    with fits.open(file, memmap=False) as hdus:
        image = next(hdu for hdu in hdus if hdu.header.get("NAXIS") == 2)
        if image.header["NAXIS1"] * image.header["NAXIS2"] > 16_000_000:
            raise ValueError("Background check exceeds the image-size limit")
        data = np.asarray(image.data).ravel()
        sample = data[::max(1, int(np.ceil(data.size / 65536)))].astype(float)
        sample = sample[np.isfinite(sample)]
        if len(sample) < 100:
            raise ValueError("Too few finite pixels for a background check")
        background = float(np.median(sample))
        noise = float(1.4826 * np.median(np.abs(sample - background)))
        header = image.header
        exposure = header.get("EXPTIME", header.get("EXPOSURE", header.get("EXP")))
        try:
            exposure = float(exposure)
            if not np.isfinite(exposure) or exposure <= 0:
                raise ValueError()
        except (ValueError, TypeError):
            exposure = None
        group = [header.get(key) for key in ("TELESCOP", "INSTRUME", "FILTER", "XBINNING", "YBINNING", "CCDSUM", "GAIN", "BAYERPAT", "XBAYROFF", "YBAYROFF")]
        return {"background_adu": background, "background_noise_adu": noise,
                "sample_count": len(sample), "exposure_seconds": exposure,
                "group": json.dumps([header["NAXIS1"], header["NAXIS2"], exposure, *group], default=str)}


def screen_sequence(measurements: dict) -> dict:
    groups = {}
    results = {name: {**value, "sequence_warning": None, "background_deviation": None,
                      "background_group_count": 0} for name, value in measurements.items()}
    for name, value in measurements.items():
        if value.get("exposure_seconds") is not None and value.get("group"):
            groups.setdefault(value["group"], []).append(name)
    for names in groups.values():
        values = np.array([measurements[name]["background_adu"] for name in names])
        median = float(np.median(values))
        # A noise-derived floor prevents zero-MAD/quantization from flagging
        # arbitrarily tiny changes. Require at least five comparable frames.
        spread = max(float(1.4826 * np.median(np.abs(values - median))),
                     float(np.median([measurements[name]["background_noise_adu"] /
                                      np.sqrt(measurements[name]["sample_count"]) for name in names])), 1.)
        for name, value in zip(names, values):
            result = results[name]
            result.update(background_group_count=len(names), background_group_median_adu=median)
            if len(names) >= 5:
                deviation = float((value - median) / spread)
                result["background_deviation"] = deviation
                if abs(deviation) > 5:
                    result["sequence_warning"] = f"Unusual sky background ({deviation:+.1f} robust deviations from {len(names)} matching frames); inspect this frame."
    return results


def add_sequence_screening(dataset: Path, review: dict, revision: str) -> dict:
    path = dataset.parent / "sequence-screening.json"
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        saved = {}
    names = {frame["path"] for frame in review["frames"]}
    if not isinstance(saved, dict) or saved.get("version") != VERSION or saved.get("revision") != revision or not isinstance(saved.get("frames"), dict) or set(saved["frames"]) != names or any(not isinstance(value, dict) for value in saved["frames"].values()):
        measured = {}
        for frame in review["frames"]:
            try:
                measured[frame["path"]] = measure_background(dataset / frame["path"]) if not frame["error"] else {"unavailable": frame["error"]}
            except (OSError, ValueError, TypeError, StopIteration) as exc:
                measured[frame["path"]] = {"unavailable": str(exc)}
        results = screen_sequence(measured)
        saved = {"version": VERSION, "revision": revision, "frames": results}
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(saved, allow_nan=False))
        temporary.replace(path)
    return {**review, "frames": [{**frame, "screening": saved["frames"][frame["path"]]} for frame in review["frames"]]}
