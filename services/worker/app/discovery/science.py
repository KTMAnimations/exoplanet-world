from __future__ import annotations

import hashlib
import math
from pathlib import Path

import numpy as np
from astropy.io import fits
from astropy.timeseries import BoxLeastSquares


from .archive import ArchiveError

VERSION = "tess-screen-3-lightkurve-leo"


def finite(value):
    value = float(value)
    return value if math.isfinite(value) else None


def load_curve(path: Path, product: dict, expected_tic: str):
    with fits.open(path, memmap=False) as hdus:
        primary, header, table = hdus[0].header, hdus[1].header, hdus[1].data
        if str(primary.get("TICID", primary.get("TIC_ID", ""))) != expected_tic:
            raise ArchiveError("The downloaded light curve does not match the requested TIC ID.")
        sector = int(primary.get("SECTOR", -1))
        if sector != int(product["sequence_number"]):
            raise ArchiveError("The downloaded light curve has an unexpected sector.")
        if header.get("TIMESYS", primary.get("TIMESYS", "")).upper() != "TDB":
            raise ArchiveError("The light curve has an unsupported time system.")
        if header.get("TIMEUNIT", "d").lower() not in {"d", "day", "days"}:
            raise ArchiveError("The light curve time unit is not days.")
        columns = set(table.names)
        flux_name = next((k for k in ("PDCSAP_FLUX", "KSPSAP_FLUX", "DET_FLUX") if k in columns), None)
        if not flux_name or "TIME" not in columns or "QUALITY" not in columns:
            raise ArchiveError("This product lacks a supported corrected flux or quality column.")
        reference = header.get("BJDREFI", primary.get("BJDREFI"))
        if reference is None:
            raise ArchiveError("The light curve is missing its BJD reference.")
        reference = float(reference) + float(header.get("BJDREFF", primary.get("BJDREFF", 0)))
        time = np.asarray(table["TIME"], dtype=float) + reference - 2457000
        flux = np.asarray(table[flux_name], dtype=float)
        raw = np.asarray(table["SAP_FLUX"], dtype=float) if "SAP_FLUX" in columns else flux.copy()
        err_name = flux_name + "_ERR"
        error = np.asarray(table[err_name], dtype=float) if err_name in columns else np.full(flux.shape, np.nan)
        keep = np.isfinite(time) & np.isfinite(flux) & (flux > 0) & (np.asarray(table["QUALITY"]) == 0)
        initial_count = len(time)
        time, flux, raw, error = (arr[keep] for arr in (time, flux, raw, error))
        order = np.argsort(time)
        time, flux, raw, error = (arr[order] for arr in (time, flux, raw, error))
        unique = np.r_[True, np.diff(time) > 0]
        time, flux, raw, error = (arr[unique] for arr in (time, flux, raw, error))
        if len(time) < 200:
            raise ArchiveError("Fewer than 200 usable cadences remain after quality filtering.")
        norm = np.median(flux)
        flux, error = flux / norm, error / norm
        raw_norm = np.nanmedian(raw)
        raw = raw / raw_norm if np.isfinite(raw_norm) and raw_norm > 0 else flux.copy()
        sigma = max(float(np.nanmedian(np.abs(np.diff(flux) - np.nanmedian(np.diff(flux)))) * 1.4826 / 2**.5), 1e-7)
        # Missing/invalid formal uncertainties use a measured cadence-to-cadence noise estimate.
        estimated_errors = int(np.sum(~np.isfinite(error) | (error <= 0)))
        error = np.where(np.isfinite(error) & (error > 0), np.maximum(error, sigma * .25), sigma)
        metadata = {"sector": sector, "pipeline": product["provenance_name"], "uri": product["dataURL"],
                    "obsid": str(product["obsid"]), "flux_column": flux_name, "quality": "QUALITY == 0",
                    "input_cadences": initial_count, "retained_cadences": len(time), "estimated_errors": estimated_errors,
                    "cadence_seconds": finite(np.median(np.diff(time)) * 86400), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "crowdsap": finite(primary.get("CROWDSAP", header.get("CROWDSAP", np.nan)))}
        return {"time": time, "flux": flux, "raw": raw, "error": error, "sector": np.full(len(time), sector), "metadata": metadata}


def detrend(time, flux, sectors, window_days=2., mask=None):
    from lightkurve import LightCurve
    trend = np.ones_like(flux)
    mask = np.zeros(len(time), dtype=bool) if mask is None else mask
    for sector in np.unique(sectors):
        indices = np.flatnonzero(sectors == sector)
        for idx in np.split(indices, np.flatnonzero(np.diff(time[indices]) > .5) + 1):
            if len(idx) < 5 or np.sum(~mask[idx]) < 5:
                trend[idx] = np.median(flux[idx])
                continue
            cadence = np.median(np.diff(time[idx]))
            width = min(len(idx) // 2 * 2 - 1, max(5, int(window_days / cadence) // 2 * 2 + 1))
            # Published Lightkurve implementation; preserve negative dips, then
            # mask detected transits when refitting the trend. No symmetric clipping.
            _, baseline = LightCurve(time=time[idx], flux=flux[idx]).flatten(
                window_length=width, polyorder=2, return_trend=True,
                mask=mask[idx], sigma=np.inf, niters=1, break_tolerance=None)
            trend[idx] = baseline.flux.value
    return np.maximum(trend, 1e-6)


def bin_series(time, flux, errors, width=5 / 1440):
    bins = np.floor((time - time.min()) / width).astype(int)
    _, inv = np.unique(bins, return_inverse=True)
    weights = 1 / errors**2
    weight = np.bincount(inv, weights=weights)
    return (np.bincount(inv, weights=time * weights) / weight,
            np.bincount(inv, weights=flux * weights) / weight,
            np.sqrt(1 / weight))


def phase(time, period, epoch):
    return ((time - epoch + period / 2) % period) - period / 2


def binned_fold(time, flux, errors, period, epoch, duration):
    ph = phase(time, period, epoch)
    half = min(period / 2, duration * 3)
    edges = np.linspace(-half, half, 81)
    rows = []
    for a, b in zip(edges[:-1], edges[1:]):
        use = (ph >= a) & (ph < b)
        if np.any(use):
            weights = 1 / errors[use]**2
            rows.append([finite((a + b) * 12), finite(np.average(flux[use], weights=weights)), finite(np.sqrt(1 / weights.sum())), int(use.sum())])
    return rows


def depth_measure(flux, errors, use, baseline):
    if np.sum(use) < 3 or np.sum(baseline) < 3:
        return None, None
    w_in, w_out = 1 / errors[use]**2, 1 / errors[baseline]**2
    return float(np.average(flux[baseline], weights=w_out) - np.average(flux[use], weights=w_in)), float(np.sqrt(1 / w_in.sum() + 1 / w_out.sum()))


def search_cadences(flux):
    # Re-evaluate after each trend fit: an unmasked deep eclipse can distort
    # the initial baseline and make adjacent, usable points look too bright.
    scatter = max(float(np.median(np.abs(np.diff(flux))) * 1.0484), 1e-7)
    return flux < 1 + max(.03, 12 * scatter)


def vet_signal(time, flux, errors, sectors, period, epoch, duration, known):
    ph = phase(time, period, epoch)
    cycles = np.round((time - epoch) / period).astype(int)
    inside = np.abs(ph) < duration / 2
    baseline = (np.abs(ph) > duration) & (np.abs(ph) < min(3 * duration, period / 2))
    depth, uncertainty = depth_measure(flux, errors, inside, baseline)
    snr = depth / uncertainty if uncertainty else None
    odd, odd_err = depth_measure(flux, errors, inside & (cycles % 2 == 1), baseline)
    even, even_err = depth_measure(flux, errors, inside & (cycles % 2 == 0), baseline)
    odd_even = abs(odd - even) / math.hypot(odd_err, even_err) if odd_err and even_err else None
    secondary, secondary_err = depth_measure(flux, errors, np.abs(phase(time, period, epoch + period / 2)) < duration / 2, baseline)
    per_transit = []
    for cycle in np.unique(cycles[inside]):
        selected = inside & (cycles == cycle)
        nearby = baseline & (cycles == cycle)
        d, e = depth_measure(flux, errors, selected, nearby)
        if d is not None:
            per_transit.append({"epoch": finite(epoch + cycle * period), "depth_ppm": finite(d * 1e6), "error_ppm": finite(e * 1e6), "points": int(selected.sum())})
    per_sector = []
    for sector in np.unique(sectors):
        use = sectors == sector
        d, e = depth_measure(flux, errors, inside & use, baseline & use)
        per_sector.append({"sector": int(sector), "depth_ppm": finite(d * 1e6) if d is not None else None,
                           "error_ppm": finite(e * 1e6) if e is not None else None})
    matches = []
    for signal in known["signals"]:
        if not signal.get("period") or signal["period"] <= 0:
            continue
        ratio = period / signal["period"]
        if any(abs(ratio / harmonic - 1) < .01 for harmonic in (.5, 1., 2.)):
            matches.append({**signal, "period_ratio": finite(ratio)})
    flags = []
    if len(per_transit) < 3:
        flags.append("Fewer than three measurable transits")
    if snr is None:
        flags.append("Insufficient data to measure transit depth")
    elif snr < 7:
        flags.append("Low transit depth SNR")
    if odd_even is not None and odd_even > 3:
        flags.append("Odd and even transit depths differ")
    if secondary_err and secondary / secondary_err > 3:
        flags.append("Possible secondary eclipse")
    if duration / period > .15:
        flags.append("Long event relative to its period")
    if matches:
        flags.append("Period or harmonic matches a catalogued signal")
    if any(check["status"] != "checked" for check in known["checks"]):
        flags.append("Some known-object catalogs could not be checked")
    return {"period_days": finite(period), "epoch_btjd": finite(epoch), "epoch_bjd_tdb": finite(epoch + 2457000),
            "duration_hours": finite(duration * 24), "depth_ppm": finite(depth * 1e6) if depth is not None else None, "depth_error_ppm": finite(uncertainty * 1e6) if uncertainty is not None else None,
            "snr": finite(snr) if snr is not None else None, "odd_even_sigma": finite(odd_even) if odd_even is not None else None,
            "secondary_sigma": finite(secondary / secondary_err) if secondary_err else None,
            "transits": len(per_transit), "events": per_transit, "sectors": per_sector, "flags": flags, "matches": matches,
            "folded": binned_fold(time, flux, errors, period, epoch, duration)}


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
        for offset in range(0, len(periods), 512):
            section = model.power(periods[offset:offset + 512], durations, objective="snr", oversample=10)
            powers[offset:offset + len(section.power)] = section.power
            idx = int(np.argmax(section.power))
            if best is None or section.power[idx] > best[0]:
                best = (float(section.power[idx]), float(section.period[idx]))
            progress(36 + iteration * 17 + int(16 * offset / len(periods)), f"Searching signal {iteration + 1} of 3 · {min(offset + 512, len(periods)):,} / {len(periods):,} trial periods")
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
