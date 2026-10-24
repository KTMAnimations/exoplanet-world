from __future__ import annotations

import hashlib
import math
from pathlib import Path

import numpy as np
from astropy.io import fits
from .bls import BoxLeastSquares


from .archive import ArchiveError

VERSION = "tess-screen-4-band-grid-multisignal"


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
        unique = np.r_[True, np.diff(time) > 0] if len(time) else np.zeros(0, dtype=bool)
        time, flux, raw, error = (arr[unique] for arr in (time, flux, raw, error))
        if len(time) < 200:
            raise ArchiveError("Fewer than 200 usable cadences remain after quality filtering.",
                               failure_kind='data_quality')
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
        # SPOC records its actual extraction aperture and physical CCD WCS.
        # Retain it for source-aware validation; a TESScut box is not the
        # extraction aperture and must never be substituted for one.
        if 'APERTURE' in hdus:
            aperture_hdu = hdus['APERTURE']
            if aperture_hdu.data is not None and aperture_hdu.data.ndim == 2 and 'CRVAL1P' in aperture_hdu.header and 'CRVAL2P' in aperture_hdu.header:
                yy, xx = np.where((np.asarray(aperture_hdu.data, dtype=np.int64) & 2) != 0)
                ah = aperture_hdu.header
                columns = (xx + 1 - ah.get('CRPIX1P', 1)) * ah.get('CDELT1P', 1) + ah['CRVAL1P']
                rows = (yy + 1 - ah.get('CRPIX2P', 1)) * ah.get('CDELT2P', 1) + ah['CRVAL2P']
                metadata['aperture_pixels'] = np.column_stack([columns, rows]).astype(int).tolist()
                metadata['aperture_convention'] = 'SPOC APERTURE bit 2, physical CCD [column,row] from alternate-P FITS WCS'
        return {"time": time, "flux": flux, "raw": raw, "error": error, "sector": np.full(len(time), sector), "metadata": metadata}


def detrend(time, flux, sectors, window_days=2., mask=None, *, sigma=np.inf, niters=1):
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
            # Lightkurve clipping excludes outliers from the trend fit only;
            # it interpolates their baseline and returns every original cadence.
            _, baseline = LightCurve(time=time[idx], flux=flux[idx]).flatten(
                window_length=width, polyorder=2, return_trend=True,
                mask=mask[idx], sigma=sigma, niters=niters, break_tolerance=None)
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
    from .catalog_policy import period_matches
    matches = period_matches(float(period), known.get('signals', []), epoch_bjd=epoch + 2457000,
                             duration_days=duration, observed_times=time + 2457000)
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
    if any(check["status"] != "checked" for check in known.get("checks", [])):
        flags.append("Some known-object catalogs could not be checked")
    return {"period_days": finite(period), "epoch_btjd": finite(epoch), "epoch_bjd_tdb": finite(epoch + 2457000),
            "duration_hours": finite(duration * 24), "depth_ppm": finite(depth * 1e6) if depth is not None else None, "depth_error_ppm": finite(uncertainty * 1e6) if uncertainty is not None else None,
            "snr": finite(snr) if snr is not None else None, "odd_even_sigma": finite(odd_even) if odd_even is not None else None,
            "secondary_sigma": finite(secondary / secondary_err) if secondary_err else None,
            "transits": len(per_transit), "events": per_transit, "sectors": per_sector, "flags": flags, "matches": matches,
            "folded": binned_fold(time, flux, errors, period, epoch, duration)}


def credible_companion(candidate):
    """A masking decision needs measured support; it is not planet validation."""
    strength = candidate.get('snr')
    return bool(strength is not None and np.isfinite(strength) and strength >= 7 and candidate.get('transits', 0) >= 2)


def candidate_mask(time, candidates, *, exclude_rank=None, padding=.8):
    """Protect all events, or conservatively exclude supported companions.

    With exclude_rank, only measured companions are excluded. Overlapping target
    transit windows are preserved and must be flagged as ambiguous by the caller;
    an alias must never erase the target's only transits before its vetting.
    """
    masked = np.zeros(len(time), dtype=bool)
    protected = np.zeros(len(time), dtype=bool)
    for candidate in candidates:
        period, epoch = candidate.get('period_days'), candidate.get('epoch_btjd')
        duration = candidate.get('duration_hours')
        if not (period and period > 0 and epoch is not None and duration and duration > 0):
            continue
        window = abs(phase(time, period, epoch)) < duration / 24 * padding
        if exclude_rank is not None and candidate.get('rank') == exclude_rank:
            protected |= window
        elif exclude_rank is None or credible_companion(candidate):
            masked |= window
    return masked & ~protected


def search_grid(pmin, pmax, span, cadence, *, max_trials=600000, materialize=True, max_duration_hours=12.):
    """Octave bands bound grid-point phase drift by the shortest tested duration.

    Unlike a global duration / baseline**2 grid, each frequency step is set by
    the longest period in its own band: drift <= T * P * df. Runtime grows
    linearly with elapsed baseline at fixed period range. Broad duration bounds
    do not require a precise stellar-density prior. The trial cap fails visibly;
    it never silently reduces resolution. See Ofir 2014, arXiv:1307.7330.
    """
    max_duration_hours = float(max_duration_hours)
    if not .5 <= max_duration_hours <= 48:
        raise ArchiveError('The maximum template duration must be between 0.5 and 48 hours.')
    templates = [.5, 1., 2., 3., 4.5, 6., 8., 12.]
    templates += [hours for hours in (18., 24., 36., 48.) if 12 < hours <= max_duration_hours]
    templates = np.asarray([hours for hours in templates if hours <= max_duration_hours])
    bands, low, trials = [], float(pmin), 0
    floor = max(.5 / 24, 2 * cadence)
    if floor > max_duration_hours / 24:
        raise ArchiveError('The requested maximum duration is shorter than two retained cadences.')
    while low < pmax:
        high = min(float(pmax), low * 2)
        durations = np.unique(np.clip(templates / 24,
                                      floor, low * .35))
        durations = durations[(durations >= floor) & (durations < low)]
        if not len(durations):
            raise ArchiveError('The selected cadence is too long for this period range.')
        # Short templates must not force every long template onto their finest
        # phase/frequency grid. Each duration group has the same drift bound.
        for lower_duration, upper_duration in ((0, 1/24), (1/24, 2/24), (2/24, 4/24), (4/24, np.inf)):
            group = durations[(durations >= lower_duration) & (durations < upper_duration)]
            if not len(group):
                continue
            df = min(group) / (span * high)
            count = max(32, int(np.ceil((1 / low - 1 / high) / df)) + 1)
            trials += count
            if trials > max_trials:
                raise ArchiveError('The phase-drift search exceeds 600,000 periods. Select a shorter coverage baseline or narrower period range.')
            periods = 1 / np.linspace(1 / high, 1 / low, count) if materialize else range(count)
            bands.append({'low': low, 'high': high, 'df': df, 'periods': periods, 'durations': group})
        low = high
    return bands


def bounded_combined_curves(curves, options):
    """Choose richest contiguous coverage within the unchanged grid budget.

    This bounds supplemental coverage only; the independent seed reference is
    unaffected, and omitted sectors are explicitly recorded as unsearched.
    """
    ordered = sorted(curves, key=lambda c: float(np.min(c['time'])))
    labels = [int(np.asarray(c['sector']).flat[0]) for c in ordered]
    def feasible(window):
        if sum(len(c['time']) for c in window) > 1000000:
            return False
        times = np.sort(np.concatenate([c['time'] for c in window]))
        span, delta = float(np.ptp(times)), np.diff(times)
        if not np.any(delta > 0) or min(options['period_max'], span*.98) <= options['period_min']:
            return False
        try:
            search_grid(options['period_min'], min(options['period_max'],span*.98), span,
                        float(np.median(delta[delta>0])), materialize=False,
                        max_duration_hours=options.get('max_duration_hours', 12.))
            return True
        except ArchiveError:
            return False
    if feasible(ordered):
        return curves, {'requested_sectors':labels, 'selected_sectors':labels, 'omitted_sectors':[], 'policy':'All requested sectors within unchanged phase-drift grid budget'}
    possible=[]
    for first in range(len(ordered)):
        for last in range(first+1,len(ordered)+1):
            window=ordered[first:last]
            if feasible(window):
                possible.append((len(window),sum(len(c['time']) for c in window),float(np.max(window[-1]['time'])),window))
    if not possible:
        return curves, {'requested_sectors':labels, 'selected_sectors':[], 'omitted_sectors':labels, 'policy':'No feasible supplemental window; original grid failure will be recorded'}
    selected=max(possible,key=lambda item:item[:3])[3]
    selected_labels=[int(np.asarray(c['sector']).flat[0]) for c in selected]
    return selected, {'requested_sectors':labels, 'selected_sectors':selected_labels,
        'omitted_sectors':[s for s in labels if s not in selected_labels],
        'policy':'Most sectors, then most retained cadences, then latest contiguous coverage window within 600,000 unchanged-resolution trials and 1,000,000 cadences',
        'reason':'Full requested baseline exceeds the supplemental search grid or cadence budget',
        'omitted_status':'Not searched by this supplemental lane; seed reference coverage is reported separately'}


def same_signal(first, second, time):
    """Only merge near-identical ephemerides with strongly overlapping events.

    Integer period ratios alone never merge signals: resonant companions and
    eclipsing-binary aliases remain independently reviewable.
    """
    p, q = first['period_days'], second['period_days']
    duration = min(first['duration_hours'], second['duration_hours']) / 24
    if abs(p - q) * np.ptp(time) / min(p, q) > duration:
        return False
    a, b = candidate_mask(time, [first], padding=.5), candidate_mask(time, [second], padding=.5)
    return bool(min(a.sum(), b.sum()) and (a & b).sum() / min(a.sum(), b.sum()) >= .8)


def _peak(model, bands, progress, iteration, maximum):
    best, samples, total = None, [], sum(len(b['periods']) for b in bands)
    done = 0
    for band in bands:
        periods, durations = band['periods'], band['durations']
        powers = np.empty(len(periods))
        for offset in range(0, len(periods), 4096):
            section = model.power(periods[offset:offset + 4096], durations, objective='snr', oversample=10)
            powers[offset:offset + len(section.power)] = section.power
            idx = int(np.argmax(section.power))
            if best is None or section.power[idx] > best[0]:
                best = (float(section.power[idx]), float(section.period[idx]), band)
            done += len(section.power)
            progress(min(87, 36 + int(50 * (iteration + done / total) / maximum)),
                     f'Searching distinct signals · attempt {iteration + 1} · {done:,} / {total:,} periods')
        if iteration == 0:
            for indices in np.array_split(np.arange(len(periods)), min(250, len(periods))):
                idx = indices[np.argmax(powers[indices])]
                samples.append([finite(periods[idx]), finite(powers[idx])])
    band = best[2]
    low = max(1 / bands[-1]['high'], 1 / best[1] - 2 * band['df'])
    high = min(1 / bands[0]['low'], 1 / best[1] + 2 * band['df'])
    # Extend around a band edge using every valid duration from adjacent bands.
    durations = band['durations']
    durations = durations[durations < 1 / high]
    refined = model.power(1 / np.linspace(low, high, 1001), durations, objective='snr', oversample=20)
    idx = int(np.argmax(refined.power))
    peak = {key: float(refined[key][idx]) for key in ('period', 'transit_time', 'duration', 'power')}
    return peak, samples


def enhanced_search(curves, known, options, progress, *, trend_model=None):
    # Repeated extractions of a sector are the same photons, not new evidence.
    labels = [int(np.asarray(c['sector']).flat[0]) for c in curves]
    if len(set(labels)) != len(labels):
        raise ArchiveError('Choose one extraction per sector; duplicate photons cannot be combined.')
    time, original, raw, error, sectors = (np.concatenate([c[key] for c in curves]) for key in ('time', 'flux', 'raw', 'error', 'sector'))
    order = np.argsort(time)
    time, original, raw, error, sectors = (arr[order] for arr in (time, original, raw, error, sectors))
    if len(time) > 1000000:
        raise ArchiveError('Choose fewer sectors: this search exceeds 1,000,000 retained cadences.')
    span = float(np.ptp(time))
    # Two observed events can span nearly the full baseline. Actual event
    # support is reported independently; this does not resolve period aliases.
    pmin, pmax = options['period_min'], min(options['period_max'], span * .98)
    if pmax <= pmin:
        raise ArchiveError('Not enough time coverage for this period range. Choose a shorter minimum period.')
    cadence = float(np.median(np.diff(time)[np.diff(time) > 0]))
    bands = search_grid(pmin, pmax, span, cadence, max_duration_hours=options.get('max_duration_hours', 12.))
    upper_sigma = options.get('upper_outlier_sigma')
    bright_outliers = np.zeros(len(time), dtype=bool)
    if upper_sigma is not None:
        from lightkurve import LightCurve
        if not 2 <= float(upper_sigma) <= 12:
            raise ArchiveError('The upper-outlier threshold must be between 2 and 12 sigma.')
        _, bright_outliers = LightCurve(time=time, flux=original).remove_outliers(
            sigma_lower=np.inf, sigma_upper=float(upper_sigma), return_mask=True)
    known_mask = np.zeros(len(time), dtype=bool)
    if options.get('mask_known'):
        for signal in known.get('signals', []):
            if signal.get('period') and signal.get('epoch'):
                duration = (signal.get('duration_hours') or 4.8) / 24
                known_mask |= abs(phase(time, signal['period'], signal['epoch'] - 2457000)) < duration
    masked = known_mask.copy()
    selected_trend = detrend if trend_model is None else trend_model
    def fit_trend(mask):
        sigma = options.get('trend_sigma')
        return selected_trend(time, original, sectors, options['trend_days'], mask | bright_outliers,
                       sigma=np.inf if sigma is None else float(sigma),
                       niters=min(5, max(1, int(options.get('trend_iterations', 1)))))
    def usable_cadences(values):
        return search_cadences(values) & ~bright_outliers
    trend = fit_trend(masked)
    flux, errors = original / trend, error / trend
    valid = usable_cadences(flux)
    candidates, periodogram, attempts = [], [], []
    maximum = min(6, max(3, int(options.get('max_signals', 3))))
    for iteration in range(maximum * 2):
        use = valid & ~masked
        if use.sum() < 200 or len(candidates) >= maximum:
            break
        tx, fy, er = bin_series(time[use], flux[use], errors[use])
        peak, samples = _peak(BoxLeastSquares(tx, fy, er), bands, progress, iteration, maximum * 2)
        if samples:
            periodogram = samples
        period, epoch, duration = (peak[k] for k in ('period', 'transit_time', 'duration'))
        signal = dict(period_days=period, epoch_btjd=epoch, duration_hours=duration * 24)
        signal_mask = candidate_mask(time, [signal])
        trend = fit_trend(masked | signal_mask)
        flux, errors = original / trend, error / trend
        valid = usable_cadences(flux)
        clean = valid & ~masked
        candidate = vet_signal(time[clean], flux[clean], errors[clean], sectors[clean], period, epoch, duration, known)
        candidate['search_snr'] = finite(peak['power'])
        candidate['search_attempt'] = iteration + 1
        duplicate = next((old for old in candidates if same_signal(old, candidate, time)), None)
        if duplicate is not None:
            duplicate.setdefault('duplicate_peaks', []).append({k: candidate[k] for k in ('period_days', 'epoch_btjd', 'duration_hours', 'search_snr')})
        else:
            candidate['rank'] = len(candidates) + 1
            candidates.append(candidate)
        attempts.append({'attempt': iteration + 1, 'rank': duplicate['rank'] if duplicate else candidate['rank'],
                         'duplicate': duplicate is not None, 'period_days': period, 'search_snr': candidate['search_snr']})
        masked |= signal_mask
        if not options.get('continue_after_weak', False) and (candidate['snr'] is None or candidate['snr'] < 5):
            break
    # A common exploratory trend protects identified event windows. Each signal
    # is measured with supported companions excluded, preserving its own events.
    trend = fit_trend(masked)
    flux, errors = original / trend, error / trend
    valid = usable_cadences(flux)
    final = []
    for candidate in candidates:
        clean = valid & ~known_mask & ~candidate_mask(time, candidates, exclude_rank=candidate['rank'])
        measured = vet_signal(time[clean], flux[clean], errors[clean], sectors[clean], candidate['period_days'],
                              candidate['epoch_btjd'], candidate['duration_hours'] / 24, known)
        overlap = candidate_mask(time, [candidate]) & candidate_mask(time, [c for c in candidates if c['rank'] != candidate['rank'] and credible_companion(c)])
        if np.any(overlap):
            measured['flags'].append('Some candidate transit windows overlap supported companions; blended cadences retained for review')
        final.append({**candidate, **measured, 'overlapping_companion_cadences': int(overlap.sum()), 'initial_measurement': {k: candidate[k] for k in ('snr', 'depth_ppm', 'flags')},
                      'companion_mask_ranks': [c['rank'] for c in candidates if c['rank'] != candidate['rank'] and credible_companion(c)],
                      'common_trend_refit': True})
    display = np.linspace(0, len(time) - 1, min(6000, len(time))).astype(int)
    points = [[finite(time[i]), finite(raw[i]), finite(flux[i]), int(sectors[i])] for i in display]
    result = {'algorithm': VERSION, 'candidates': final, 'periodogram': sorted(periodogram), 'curve': points,
            'cadences': len(time), 'display_cadences': len(points), 'time_system': 'BTJD = BJD_TDB − 2457000',
            'searched_period_days': [pmin, pmax], 'trial_periods': sum(len(b['periods']) for b in bands), 'search_bin_minutes': 5,
            'search_policy': {'grid': 'period-band grid spacing <= shortest duration; nearest-point drift <= half duration', 'two_event_search': True,
                'maximum_signals': maximum, 'maximum_attempts': maximum * 2, 'sector_detrending': 'independent',
                'bands': [{'period_days': [b['low'], b['high']], 'durations_hours': (b['durations'] * 24).tolist(),
                           'trial_periods': len(b['periods']), 'frequency_step': b['df']} for b in bands], 'attempts': attempts},
            'quality_rejected': sum(c['metadata']['input_cadences'] - c['metadata']['retained_cadences'] for c in curves),
            'columns': ['time_btjd', 'raw_normalized', 'corrected_normalized', 'detrended_normalized', 'flux_error', 'sector', 'included_in_search'],
            'csv_data': np.column_stack((time, raw, original, flux, errors, sectors, valid.astype(int)))}
    if upper_sigma is not None:
        result['search_policy']['upper_outlier_clipping'] = {
            'implementation': 'Lightkurve.remove_outliers, before any trend fit',
            'sigma_upper': float(upper_sigma), 'sigma_lower': 'infinite',
            'excluded_from_search_and_trend_fit': int(np.sum(bright_outliers)),
            'original_cadences_preserved': True,
        }
    return result


def search(curves, known, options, progress):
    """Preserve seed-sector reference detections if supplemental work fails.

    Both lanes retain their numerical arrays and declared measurement policy.
    Survey expansion never changes which photons the reference search sees.
    """
    from .legacy_search import search as reference_search
    from .search_cache import cached_enhanced_search
    baseline, unavailable = None, None
    labels = [int(np.asarray(c['sector']).flat[0]) for c in curves]
    if len(labels) != len(set(labels)):
        raise ArchiveError('Choose one extraction per sector; duplicate photons cannot be combined.')
    requested_reference = options.get('reference_sectors')
    reference_labels = set(int(s) for s in requested_reference) if requested_reference is not None else set(labels)
    reference_curves = [c for c, sector in zip(curves, labels) if sector in reference_labels]
    try:
        if not reference_curves or reference_labels - set(labels):
            raise ArchiveError('The requested reference-sector inputs are unavailable.')
        baseline = reference_search(reference_curves, known, options,
            lambda value, message: progress(int(value * .45), 'Reference lane · ' + message))
    except ArchiveError as exc:
        unavailable = str(exc)
    lanes, meta, merged = {}, {}, []
    if baseline is not None:
        rows = np.asarray(list(baseline.pop('csv_data')), dtype=float)
        lanes['baseline'] = {'columns': baseline['columns'], 'rows': rows}
        meta['baseline'] = {'algorithm': baseline['algorithm'], 'companion_policy': 'previous_ranks',
                            'searched_period_days': baseline['searched_period_days'], 'trial_periods': baseline['trial_periods'],
                            'covered_sectors': sorted(reference_labels),
                            'source_revision': '8ec6740d0a2d901ebcb8da2331fe6c6e148298d6'}
        merged = [{**c, 'analysis_lane': 'baseline', 'lane_rank': c['rank']} for c in baseline['candidates']]
    else:
        meta['baseline'] = {'status': 'unavailable', 'reason': unavailable, 'requested_sectors': sorted(reference_labels)}
    enhanced_options = {**options, 'max_signals': min(3, int(options.get('max_signals', 3)))}
    try:
        enhanced_curves, coverage = bounded_combined_curves(curves, enhanced_options)
        enhanced = cached_enhanced_search(enhanced_curves, known, enhanced_options,
            lambda value, message: progress(45 + int(value * .5), 'Expanded lane · ' + message), compute=enhanced_search)
        expanded_data = enhanced.pop('csv_data')
        expanded_rows = np.asarray(expanded_data if isinstance(expanded_data, np.ndarray) else list(expanded_data), dtype=float)
    except Exception as exc:
        if baseline is None:
            raise
        # A supplementary numerical/grid/cache failure must never discard a
        # successful reference detection. Cancellation still propagates.
        meta['enhanced'] = {'status': 'failed', 'reason': str(exc), 'error_type': type(exc).__name__,
                            'requested_sectors': sorted(labels), 'signals': []}
        baseline.update(algorithm=VERSION + '-reference-guard', candidates=merged, lane_data=lanes,
            analysis_lanes=meta, csv_data=rows, reference_covered_sectors=sorted(reference_labels),
            enhanced_covered_sectors=[], initial_coverage=locals().get('coverage'), detection_policy='Preserved reference detections; supplemental expanded search failed')
        return baseline
    lanes['enhanced'] = {'columns': enhanced['columns'], 'rows': expanded_rows}
    meta['enhanced'] = {'algorithm': enhanced['algorithm'], 'companion_policy': 'supported_companions_preserving_target_windows',
                       'covered_sectors': coverage['selected_sectors'], 'searched_period_days': enhanced['searched_period_days'],
                       'search_policy': enhanced['search_policy']}
    original_candidates = enhanced['candidates']
    for candidate in original_candidates:
        duplicate = next((old for old in merged if same_signal(old, candidate, expanded_rows[:, 0])), None)
        if duplicate is not None:
            duplicate.setdefault('alternative_search_evidence', []).append({**candidate, 'analysis_lane': 'enhanced', 'lane_rank': candidate['rank']})
            continue
        merged.append({**candidate, 'analysis_lane': 'enhanced', 'lane_rank': candidate['rank'], 'rank': len(merged) + 1})
    enhanced.update(algorithm=VERSION + '-reference-guard', candidates=merged, lane_data=lanes,
                    analysis_lanes=meta, detection_policy='Preserved reference detections plus supplemental expanded-search signals; no per-candidate metric cherry-picking',
                    csv_data=expanded_rows, trial_periods=enhanced['trial_periods'] + (baseline['trial_periods'] if baseline else 0),
                    reference_covered_sectors=sorted(reference_labels) if baseline is not None else [], enhanced_covered_sectors=coverage['selected_sectors'], initial_coverage=coverage)
    enhanced['analysis_lanes']['enhanced']['signals'] = original_candidates
    return enhanced
