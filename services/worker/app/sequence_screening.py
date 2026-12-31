"""read only sky background and star checks"""
import json
import math
from pathlib import Path

import numpy as np

from .image_analysis import _median, image_too_large

VERSION = 6
RISE_VERSION = 1
#flag only pronounced background outliers
FLAG_SIGMA = 8.0
#cloud dims all stars together
FAINT_FRACTION = 0.25


def stale_rise_measurement(row):
    if not isinstance(row, dict) or row.get("rise_screening") == RISE_VERSION:
        return False
    group = str(row.get("group", "")).upper()
    if "LIVERPOOL TELESCOPE" not in group or "RISE" not in group:
        return False
    try:
        settings = json.loads(row["group"])
        if len(settings) == 2:
            settings = json.loads(settings[0])
        return (settings[:2] == [513, 513] and str(settings[4]).strip().upper() == "LIVERPOOL TELESCOPE"
                and str(settings[5]).strip().upper() == "RISE")
    except (TypeError, ValueError, IndexError, KeyError):
        return False


def current_screening(saved):
    if saved.get("screening_version") != VERSION:
        return False
    #older rise checks lack stellar profiles
    measurements = saved.get("_measurements")
    if isinstance(measurements, dict) and any(map(stale_rise_measurement, measurements.values())):
        return False
    frames = saved.get("frames", {})
    return isinstance(frames, dict) and not any(stale_rise_measurement(frame.get("screening")) for frame in frames.values()
                   if isinstance(frame, dict))


def _exact_bright_mean(values, count):
    """try a smaller partition without changing summation"""
    if len(values) < 131072:
        return None
    try:
        sample = values[::len(values) // 16384]
        threshold = np.partition(sample, -32)[-32]
        #skip unlikely full precision candidates
        if threshold <= 0 or math.fmod(threshold, math.ulp(float(threshold) * count)):
            return None
        mask = values >= threshold
        selected = np.count_nonzero(mask)
        #verify coverage independently of sampling
        if count <= selected <= 16384:
            candidates = values[mask]
            candidates.partition(selected - count)
            top = candidates[-count:]
            #all positive partial sums fit exactly
            bound = float(top.max()) * count
            if math.isfinite(bound) and not np.any(np.remainder(top, math.ulp(bound))):
                return top.mean()
    except (MemoryError, FloatingPointError):
        pass  #keep original order on failure
    return None


def star_signal(data) -> float | None:
    """mean of brightest pixels above typical"""
    height, width = data.shape[0] // 2 * 2, data.shape[1] // 2 * 2
    #compare adjacent pixels without reshaping
    pairs = data[:height, :width]
    low = np.minimum(pairs[::2, ::2], pairs[::2, 1::2])
    np.minimum(low, pairs[1::2, ::2], out=low)
    np.minimum(low, pairs[1::2, 1::2], out=low)
    low = low.ravel().astype(float, copy=False)
    valid = np.isfinite(low)
    if not valid.all():
        low = low[valid]
    if len(low) < 1000:
        return None
    count = max(50, len(low) // 5000)
    bright = _exact_bright_mean(low, count)
    if bright is None:
        bright = np.partition(low, len(low) - count)[-count:].mean()
    return float(bright - _median(low, overwrite_input=True))


def _upper_median(values: np.ndarray) -> float:
    """upper median matches transitlab"""
    ordered = np.sort(values)
    return float(ordered[len(ordered) // 2])


def measure_background(file: Path) -> dict:
    from .calibration import read_image
    data, header = read_image(file, calibrated=True)
    return measure_background_pixels(data, header)


def measure_background_pixels(data, header) -> dict:
    if data.ndim != 2 or image_too_large(data.shape[1], data.shape[0], header=header):
        raise ValueError("Background check exceeds the image-size limit")
    from .color_camera import identification_pixels
    data = identification_pixels(data, header)
    stars = star_signal(data)
    #sample regular grid and use lower quartile
    sample = data[::max(1, data.shape[0] // 100), ::max(1, data.shape[1] // 100)].ravel().astype(float)
    sample = sample[np.isfinite(sample)]
    if len(sample) < 100:
        raise ValueError("Too few finite pixels for a background check")
    quartile = len(sample) // 4
    background = float(np.partition(sample, quartile)[quartile])
    noise = float(1.4826 * np.median(np.abs(sample - np.median(sample))))
    exposure = header.get("EXPTIME", header.get("EXPOSURE", header.get("EXP")))
    try:
        exposure = float(exposure)
        if not np.isfinite(exposure) or exposure <= 0:
            raise ValueError()
    except (ValueError, TypeError):
        exposure = None
    unit = str(header.get("BUNIT", "")).strip() or "image units"
    group = [header.get(key) for key in ("TELESCOP", "INSTRUME", "FILTER", "XBINNING", "YBINNING", "CCDSUM", "GAIN", "BAYERPAT", "XBAYROFF", "YBAYROFF")]
    rise = {}
    if (data.shape == (513, 513) and str(header.get("INSTRUME", "")).strip().upper() == "RISE"
            and str(header.get("TELESCOP", "")).strip().upper() == "LIVERPOOL TELESCOPE"):
        from .rise_registration import field_warning
        rise["rise_screening"] = RISE_VERSION
        warning = field_warning(data, header)
        if warning:
            rise["rise_warning"] = warning
    return {"background_adu": background, "background_noise_adu": noise, "star_signal_adu": stars,
            "unit": unit, **rise,
            "sample_count": len(sample), "exposure_seconds": exposure,
            "group": json.dumps([header["NAXIS1"], header["NAXIS2"], exposure, unit, *group], default=str)}


def screen_sequence(measurements: dict) -> dict:
    groups = {}
    results = {name: {**value, "sequence_warning": None, "star_warning": value.get("rise_warning"), "background_deviation": None,
                      "background_group_count": 0} for name, value in measurements.items()}
    for name, value in measurements.items():
        if value.get("exposure_seconds") is not None and value.get("group"):
            groups.setdefault(value["group"], []).append(name)
    for names in groups.values():
        values = np.array([measurements[name]["background_adu"] for name in names])
        median = _upper_median(values)
        #group comparison with conservative threshold
        spread = max(1.4826 * _upper_median(np.abs(values - median)), 1.)
        #failed profiles cannot set stellar baseline
        stars = np.array([np.nan if measurements[name].get("rise_warning") else measurements[name].get("star_signal_adu") or np.nan
                          for name in names], dtype=float)
        #clearest tenth sets reference brightness
        clearest = float(np.nanpercentile(stars, 90)) if len(names) >= 5 and np.isfinite(stars).sum() >= 5 else 0.
        noise = float(np.median([measurements[name]["background_noise_adu"] for name in names]))
        if clearest > 10 * max(noise, 1.):
            for name, signal in zip(names, stars):
                if np.isfinite(signal):
                    fraction = max(float(signal / clearest), 0.)
                    results[name]["star_fraction"] = fraction
                    if fraction < FAINT_FRACTION:
                        results[name]["star_warning"] = (
                            f"Stars {round((1 - fraction) * 100)}% fainter than this night's clearest frames; cloud is likely.")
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
                        f"Unusual sky background ({difference:+.1f} {result.get('unit', 'image units')}, {deviation:+.1f} robust deviations "
                        f"from {len(names)} matching frames; threshold {FLAG_SIGMA:g}); inspect this frame."
                    )
    return results
