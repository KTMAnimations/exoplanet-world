"""Read-only sequence background checks inspired by TransitLab's robust scan.

Compare only matching detector/filter/exposure groups. This is advisory image
screening, not cloud detection or a scientific validity score.
"""
import json
from pathlib import Path

import numpy as np
from astropy.io import fits

VERSION = 2


def _local_background(values: np.ndarray, times: np.ndarray, order: np.ndarray, index: int) -> tuple | None:
    """Estimate a nearby trend without using the frame being tested.

    Use up to five chronological peers on each side. Two on each side are
    required: do not extrapolate twilight trends at sequence boundaries or
    infer time order from filenames. The median pairwise slope and joint
    median intercept are the robust Theil-Sen estimate.
    """
    time = times[index]
    if not np.isfinite(time):
        return None
    ordered_times = times[order]
    left = int(np.searchsorted(ordered_times, time, side="left"))
    right = int(np.searchsorted(ordered_times, time, side="right"))
    before, after = order[max(0, left - 5):left], order[right:right + 5]
    if len(before) < 2 or len(after) < 2:
        return None
    peers = np.concatenate((before, after))
    x, y = times[peers] - time, values[peers]
    first, second = np.triu_indices(len(peers), 1)
    distinct = x[first] != x[second]
    slope = float(np.median((y[second[distinct]] - y[first[distinct]]) /
                            (x[second[distinct]] - x[first[distinct]])))
    expected = float(np.median(y - slope * x))
    residuals = y - (expected + slope * x)
    spread = float(1.4826 * np.median(np.abs(residuals - np.median(residuals))))
    return expected, spread, peers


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
        times = np.array([measurements[name].get("jd") if measurements[name].get("jd") is not None else np.nan for name in names], dtype=float)
        timed = np.flatnonzero(np.isfinite(times))
        order = timed[np.argsort(times[timed])]
        noise = np.array([measurements[name]["background_noise_adu"] for name in names])
        median = float(np.median(values))
        group_spread = float(1.4826 * np.median(np.abs(values - median)))
        for index, (name, value) in enumerate(zip(names, values)):
            result = results[name]
            result.update(background_group_count=len(names), background_group_median_adu=median)
            if len(names) >= 5:
                local = _local_background(values, times, order, index)
                if local is None and len(order):
                    # Measurements remain available, but an unsupported local
                    # trend is not evidence that this frame needs exclusion.
                    continue
                expected, spread, peers = local if local is not None else (median, group_spread, np.arange(len(names)))
                # Pixel noise is a conservative practical floor, not the tiny
                # statistical uncertainty of a median over 65,536 samples.
                # This advisory score is not a photometric significance test.
                spread = max(spread, float(np.median(noise[peers])), float(noise[index]), 1.)
                difference = float(value - expected)
                deviation = difference / spread
                result["background_deviation"] = deviation
                result.update(background_expected_adu=expected, background_difference_adu=difference,
                              background_comparison="local-trend" if local is not None else "group-median")
                # Require a material change as well as a robust departure.
                # Five percent is a conservative screening policy, not a
                # detector-independent scientific rejection threshold.
                if abs(deviation) > 5 and abs(difference) > max(5., .05 * max(abs(expected), abs(float(value)))):
                    comparison = "nearby background trend" if local is not None else "matching-frame median"
                    result["sequence_warning"] = f"Unusual sky background ({difference:+.1f} ADU versus {comparison}; expected {expected:.1f} ADU); inspect this frame."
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
