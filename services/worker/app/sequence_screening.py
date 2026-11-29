"""Read-only sequence checks: sky background (after TransitLab's robust scan) and star brightness.

Compare only matching detector/filter/exposure groups. Both checks are
advisory image screening, not a scientific validity score.
"""
import json
from pathlib import Path

import numpy as np

VERSION = 6
# Background changes alone do not establish poor photometry. Keep this
# advisory flag for pronounced outliers rather than ordinary sky variation.
FLAG_SIGMA = 8.0
# Cloud dims every star in a frame together. Airmass and seeing took a clear
# Liverpool night down to 0.46 of its best frames; cloud on a MicroObservatory
# night took frames to 0.01-0.06.
FAINT_FRACTION = 0.25


def star_signal(data) -> float | None:
    """Mean of the brightest star pixels above the typical pixel.

    The minimum of each 2x2 block drops single hot pixels and cosmic-ray hits.
    """
    height, width = data.shape[0] // 2 * 2, data.shape[1] // 2 * 2
    low = data[:height, :width].reshape(height // 2, 2, width // 2, 2).min(axis=(1, 3)).ravel().astype(float)
    low = low[np.isfinite(low)]
    if len(low) < 1000:
        return None
    count = max(50, len(low) // 5000)
    return float(np.partition(low, len(low) - count)[-count:].mean() - np.median(low))


def _upper_median(values: np.ndarray) -> float:
    """Use TransitLab's sorted middle element, including for even-sized sets."""
    ordered = np.sort(values)
    return float(ordered[len(ordered) // 2])


def measure_background(file: Path) -> dict:
    from .calibration import read_image
    data, header = read_image(file, calibrated=True)
    return measure_background_pixels(data, header)


def measure_background_pixels(data, header) -> dict:
    if data.size > 16_777_216:
        raise ValueError("Background check exceeds the image-size limit")
    from .color_camera import identification_pixels
    data = identification_pixels(data, header)
    stars = star_signal(data)
    # TransitLab samples a regular grid of roughly 100 rows/columns and
    # uses its lower quartile to limit contributions from bright sources.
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
        # Keep the robust group comparison, with a conservative alert threshold.
        spread = max(1.4826 * _upper_median(np.abs(values - median)), 1.)
        stars = np.array([measurements[name].get("star_signal_adu") or np.nan for name in names], dtype=float)
        # The clearest tenth of the night sets the reference, so a night that is mostly cloud is still flagged.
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
