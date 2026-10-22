"""Preserved 8ec6740 scientific search lane for paired no-loss regression.

Only BLS call chunk size changes (4096 versus 512); all trial values, objectives,
masking, stopping and candidate measurements are retained. New scientifically
expanded searches cannot displace these detections or rewrite their evidence.
"""
import numpy as np
from astropy.timeseries import BoxLeastSquares
from .archive import ArchiveError
from .science import detrend, bin_series, phase, finite, search_cadences, vet_signal
VERSION = 'tess-screen-3-lightkurve-leo-reference-8ec6740'

def search(curves, known, options, progress):
    time, original, raw, error, sectors = (np.concatenate([c[key] for c in curves]) for key in ("time", "flux", "raw", "error", "sector"))
    order = np.argsort(time)
    time, original, raw, error, sectors = (arr[order] for arr in (time, original, raw, error, sectors))
    if len(time) > 150000:
        raise ArchiveError("Choose fewer sectors: this search exceeds 150,000 cadences.")
    span = float(np.ptp(time))
    if span > 120:
        raise ArchiveError("Select sectors spanning at most 120 days per search. Compare separate searches for widely spaced sectors.")
    pmin, pmax = options["period_min"], min(options["period_max"], span / 2)
    if pmax <= pmin:
        raise ArchiveError("Not enough time coverage for this period range. Choose a shorter minimum period.")
    cadence = np.median(np.diff(time)[np.diff(time) > 0])
    durations = np.unique(np.clip(np.array([1., 2., 3., 4.5, 6.]) / 24, max(1 / 24, 2 * cadence), pmin * .35))
    durations = durations[(durations < pmin) & (durations > 0)]
    if not len(durations):
        raise ArchiveError("The selected cadence is too long for this period range.")
    df = min(durations) / span**2 * 2
    count = int(np.ceil((1 / pmin - 1 / pmax) / df)) + 1
    if count > 220000:
        raise ArchiveError("Choose fewer adjacent sectors or increase the minimum period to keep this search within its compute budget.")
    periods = 1 / np.linspace(1 / pmax, 1 / pmin, max(100, count))
    masked = np.zeros(len(time), dtype=bool)
    if options.get("mask_known"):
        for signal in known["signals"]:
            if signal.get("period") and signal.get("epoch"):
                masked |= np.abs(phase(time, signal["period"], signal["epoch"] - 2457000)) < .2
    trend = detrend(time, original, sectors, options["trend_days"], masked)
    flux, errors = original / trend, error / trend
    # Remove high positive excursions only. Negative transit-shaped dips are retained.
    valid = search_cadences(flux)
    candidates, periodogram = [], []
    for iteration in range(3):
        use = valid & ~masked
        if use.sum() < 200:
            break
        tx, fy, er = bin_series(time[use], flux[use], errors[use])
        model = BoxLeastSquares(tx, fy, er)
        best = None
        powers = np.empty(len(periods))
        for offset in range(0, len(periods), 4096):
            section = model.power(periods[offset:offset + 4096], durations, objective="snr", oversample=10)
            powers[offset:offset + len(section.power)] = section.power
            idx = int(np.argmax(section.power))
            if best is None or section.power[idx] > best[0]:
                best = (float(section.power[idx]), float(section.period[idx]))
            progress(36 + iteration * 17 + int(16 * offset / len(periods)), f"Searching signal {iteration + 1} of 3 · {min(offset + 4096, len(periods)):,} / {len(periods):,} trial periods")
        if iteration == 0:
            # Retain each bucket's maximum, preserving narrow peaks in the display.
            for indices in np.array_split(np.arange(len(periods)), min(1600, len(periods))):
                idx = indices[np.argmax(powers[indices])]
                periodogram.append([finite(periods[idx]), finite(powers[idx])])
        local_freq = np.linspace(max(1 / pmax, 1 / best[1] - 2 * df), min(1 / pmin, 1 / best[1] + 2 * df), 1001)
        refined = model.power(1 / local_freq, durations, objective="snr", oversample=20)
        idx = int(np.argmax(refined.power))
        period, epoch, duration = (float(refined[key][idx]) for key in ("period", "transit_time", "duration"))
        signal_mask = np.abs(phase(time, period, epoch)) < duration * .8
        # Refit the baseline with identified events masked to reduce attenuation of the depth.
        trend = detrend(time, original, sectors, options["trend_days"], masked | signal_mask)
        flux, errors = original / trend, error / trend
        valid = search_cadences(flux)
        clean = valid & ~masked
        candidate = vet_signal(time[clean], flux[clean], errors[clean], sectors[clean], period, epoch, duration, known)
        candidate["rank"] = iteration + 1
        candidate["search_snr"] = finite(refined.power[idx])
        candidates.append(candidate)
        masked |= signal_mask
        if candidate["snr"] is None or candidate["snr"] < 5:
            break
    display = np.linspace(0, len(time) - 1, min(6000, len(time))).astype(int)
    points = [[finite(time[i]), finite(raw[i]), finite(flux[i]), int(sectors[i])] for i in display]
    return {"algorithm": VERSION, "candidates": candidates, "periodogram": sorted(periodogram), "curve": points,
            "cadences": len(time), "display_cadences": len(points), "time_system": "BTJD = BJD_TDB − 2457000",
            "searched_period_days": [pmin, pmax], "trial_periods": len(periods), "search_bin_minutes": 5,
            "quality_rejected": sum(c["metadata"]["input_cadences"] - c["metadata"]["retained_cadences"] for c in curves),
            "columns": ["time_btjd", "raw_normalized", "corrected_normalized", "detrended_normalized", "flux_error", "sector", "included_in_search"],
            "csv_data": zip(time, raw, original, flux, errors, sectors, valid.astype(int))}
