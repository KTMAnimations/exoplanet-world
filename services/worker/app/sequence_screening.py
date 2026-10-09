"""Read-only sequence background checks inspired by TransitLab's robust scan.

Compare only matching detector/filter/exposure groups. This is advisory image
screening, not cloud detection or a scientific validity score.
"""
import json
from pathlib import Path

import numpy as np
from astropy.io import fits

VERSION = 4
# Background changes alone do not establish poor photometry. Keep this
# advisory flag for pronounced outliers rather than ordinary sky variation.
FLAG_SIGMA = 8.0


def _upper_median(values: np.ndarray) -> float:
    """Use TransitLab's sorted middle element, including for even-sized sets."""
    ordered = np.sort(values)
    return float(ordered[len(ordered) // 2])


def measure_background(file: Path) -> dict:
    with fits.open(file, memmap=False) as hdus:
        image = next(hdu for hdu in hdus if hdu.header.get("NAXIS") == 2)
        if image.header["NAXIS1"] * image.header["NAXIS2"] > 16_000_000:
            raise ValueError("Background check exceeds the image-size limit")
        data = np.asarray(image.data)
        from .color_camera import identification_pixels
        data = identification_pixels(data, image.header)
        # TransitLab samples a regular grid of roughly 100 rows/columns and
        # uses its lower quartile to limit contributions from bright sources.
        sample = data[::max(1, data.shape[0] // 100), ::max(1, data.shape[1] // 100)].ravel().astype(float)
        sample = sample[np.isfinite(sample)]
        if len(sample) < 100:
            raise ValueError("Too few finite pixels for a background check")
        quartile = len(sample) // 4
        background = float(np.partition(sample, quartile)[quartile])
        noise = float(1.4826 * np.median(np.abs(sample - np.median(sample))))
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
        median = _upper_median(values)
        # Keep the robust group comparison, with a conservative alert threshold.
        spread = max(1.4826 * _upper_median(np.abs(values - median)), 1.)
        for name, value in zip(names, values):
            result = results[name]
            result.update(background_group_count=len(names), background_group_median_adu=median)
            if len(names) >= 5:
                difference = float(value - median)
                deviation = difference / spread
                result.update(background_deviation=deviation, background_expected_adu=median,
                              background_difference_adu=difference, background_comparison="group-median",
                              background_flag_sigma=FLAG_SIGMA)
                if abs(deviation) > FLAG_SIGMA:
                    result["sequence_warning"] = (
                        f"Unusual sky background ({difference:+.1f} ADU, {deviation:+.1f} robust deviations "
                        f"from {len(names)} matching frames; threshold {FLAG_SIGMA:g}); inspect this frame."
                    )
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
                measured[frame["path"]] = {**measure_background(dataset / frame["path"]), "jd": frame.get("jd")} if not frame["error"] else {"unavailable": frame["error"]}
            except (OSError, ValueError, TypeError, StopIteration) as exc:
                measured[frame["path"]] = {"unavailable": str(exc)}
        results = screen_sequence(measured)
        saved = {"version": VERSION, "revision": revision, "frames": results}
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(saved, allow_nan=False))
        temporary.replace(path)
    return {**review, "frames": [{**frame, "screening": saved["frames"][frame["path"]]} for frame in review["frames"]]}
