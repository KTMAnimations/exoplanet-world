"""read only sky background and star checks"""
import json
from pathlib import Path

import numpy as np

from .image_analysis import _median, image_too_large

VERSION = 6
#flag only pronounced background outliers
FLAG_SIGMA = 8.0
#cloud dims all stars together
FAINT_FRACTION = 0.25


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
    return float(np.partition(low, len(low) - count)[-count:].mean() - _median(low, overwrite_input=True))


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
    return {"background_adu": background, "background_noise_adu": noise, "star_signal_adu": stars,
            "unit": unit,
            "sample_count": len(sample), "exposure_seconds": exposure,
            "group": json.dumps([header["NAXIS1"], header["NAXIS2"], exposure, unit, *group], default=str)}


def screen_sequence(measurements: dict) -> dict:
    groups = {}
    results = {name: {**value, "sequence_warning": None, "star_warning": None, "background_deviation": None,
                      "background_group_count": 0} for name, value in measurements.items()}
    for name, value in measurements.items():
        if value.get("exposure_seconds") is not None and value.get("group"):
            groups.setdefault(value["group"], []).append(name)
    for names in groups.values():
        values = np.array([measurements[name]["background_adu"] for name in names])
        median = _upper_median(values)
        #group comparison with conservative threshold
        spread = max(1.4826 * _upper_median(np.abs(values - median)), 1.)
        stars = np.array([measurements[name].get("star_signal_adu") or np.nan for name in names], dtype=float)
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
