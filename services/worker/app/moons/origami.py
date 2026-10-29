"""Transit Origami screening, following Kipping (2021), equations 6 and 9.

This implementation propagates the recorded local Gaussian timing covariance,
not posterior samples. It masks planetary contacts, profiles an independent
constant in each epoch, and searches a fixed mass-ratio grid. Scores are local
likelihood improvements; upstream controls must calibrate the entire procedure.
The approximation assumes one dominant, slowly moving, approximately coplanar
moon. An alignment is not a physical orbital solution or a moon probability.
"""
import math
import numpy as np
from scipy.special import ndtr

from .measurements import windows, transit_duration
from .model import DAY, G, planet_flux

VERSION = 'transit-origami-1'


def binned(pieces, *, extent=3., bins=120):
    edges = np.linspace(-extent, extent, bins+1)
    weight = np.zeros(bins); weighted = np.zeros(bins); square = np.zeros(bins)
    samples = np.zeros(bins, int); transits = np.zeros(bins, int)
    for x, y, error in pieces:
        labels = np.searchsorted(edges, x, side='right')-1
        good = (labels >= 0) & (labels < bins) & np.isfinite(y) & (error > 0)
        labels = labels[good]; w = 1/error[good]**2
        weight += np.bincount(labels, weights=w, minlength=bins)
        weighted += np.bincount(labels, weights=w*y[good], minlength=bins)
        square += np.bincount(labels, weights=w*y[good]**2, minlength=bins)
        samples += np.bincount(labels, minlength=bins)
        transits[np.unique(labels)] += 1
    rows = []
    for i in np.flatnonzero(weight > 0):
        mean = weighted[i]/weight[i]
        rows.append([float((edges[i]+edges[i+1])/2), float(mean*1e6),
                     float(1/np.sqrt(weight[i])*1e6), int(samples[i]), int(transits[i])])
    return {'columns': ['time_in_transit_durations', 'relative_flux_ppm', 'error_ppm', 'cadences', 'transits'], 'points': rows}


def prepare(curves, measurements, indicators, companions):
    # Exactly the same deduplicated epochs set the timing fit and the fold.
    events = indicators.get('events', [])
    lookup = {(event['sector'], event['cycle']): event for event in events}
    prepared = []; residuals = []
    for curve, measurement in zip(curves, measurements):
        planet = measurement.get('planet')
        if not planet:
            continue
        for window in windows(curve, planet, transit_duration(planet), companions=companions, target_id=measurement['target']):
            event = lookup.get((window['sector'], window['cycle']))
            if event is None:
                continue
            time = window['time']; duration = event['duration_hours']/24
            baseline = np.polynomial.polynomial.polyval(
                (time-event['baseline_center_btjd'])/event['baseline_half_days'], event['baseline'])
            keep = ~window['overlap'] & (baseline > 0)
            time = time[keep]; baseline = baseline[keep]
            flux = window['flux'][keep]/baseline
            inflation = math.sqrt(event['noise_variance_scale'])*event['red_noise_beta']
            error = window['error'][keep]/baseline*inflation
            relative = (time-event['midpoint_btjd'])/duration
            shape = planet_flux((time-event['midpoint_btjd'])/event['stretch'],
                {**planet, 'epoch': 0., 'radius_ratio': event['radius_ratio']},
                window['exposure_seconds']/event['stretch'], subsamples=event['integration_samples'])
            residuals.append((relative, flux-shape, error))
            # Conservative contact padding from local errors, plus half an
            # exposure: no cadence containing the planet enters the moon fold.
            padding = 2*(event['midpoint_error_seconds']/DAY+event['duration_error_hours']/48)+window['exposure_seconds']/DAY/2
            outside = np.abs(time-event['midpoint_btjd']) > duration/2+padding
            if np.sum(outside) < 10:
                continue
            prepared.append({'time': time[outside], 'flux': flux[outside]-1, 'error': error[outside],
                'duration': duration, 'event': event, 'exposure': window['exposure_seconds']/DAY})
    return prepared, binned(residuals)


def scan(curves, measurements, indicators, *, companions=(), trials=256, emit=lambda value: None):
    records, stack = prepare(curves, measurements, indicators, companions)
    common = {'version': VERSION, 'moon_confirmed': False, 'residual_stack': stack,
        'reference': 'https://arxiv.org/abs/2108.02903',
        'assumptions': ['One dominant moon; slow moon motion during transit; approximately coplanar geometry.',
            'Local Gaussian timing errors propagated through the shared linear ephemeris; not posterior sampling.',
            'Planet contacts and their uncertainty margins are excluded; per-transit constants are profiled.'],
        'calibration': 'Grid-search score; significance requires matching upstream null and injection controls.'}
    events = indicators.get('events', [])
    if len(events) < 6 or len(records) < 3:
        return {**common, 'state': 'insufficient-events', 'reason': 'At least six measured midpoints and three unmasked transit windows are needed.', 'scan': []}
    epoch = np.asarray([event['epoch_number'] for event in events], float)
    mids = np.asarray([event['midpoint_btjd'] for event in events])
    errors = np.asarray([event['midpoint_error_seconds']/DAY for event in events])
    design = np.column_stack([np.ones(len(events)), epoch-epoch.mean()])
    matrix = design/errors[:, None]
    covariance = np.linalg.pinv(matrix.T@matrix, rcond=1e-12)
    coefficients = covariance@(matrix.T@((mids-mids.mean())/errors))
    barycentre = mids.mean()+design@coefficients
    variance = np.sum((design@covariance)*design, axis=1)
    lookup = {(event['sector'], event['cycle']): i for i, event in enumerate(events)}
    planet = next(measurement['planet'] for measurement in measurements if measurement.get('planet'))
    minimum = 1e-4; maximum = .2; physical_bound = False
    timing_peak=indicators.get('timing',{}).get('peaks',[None])[0] if indicators.get('timing',{}).get('peaks') else None
    # Only a lower amplitude bound may restrict the grid. A noisy largest
    # individual residual must not exclude an otherwise admissible moon.
    amplitude=0.
    if timing_peak:
        amplitude=max(0.,timing_peak['amplitude_seconds']/DAY-
                      2*np.sqrt(np.trace(np.asarray(timing_peak['amplitude_components_covariance']))))
    if planet.get('planet_mass_kg', 0) > 0 and planet.get('stellar_radius_m', 0) > 0 and amplitude > 0:
        stellar_mass = 4*np.pi**2*(planet['a_rs']*planet['stellar_radius_m'])**3/(G*(planet['period']*DAY)**2)
        ratio = .95*(planet['planet_mass_kg']/(3*stellar_mass))**(1/3)/(2*np.pi/planet['period']*amplitude)
        if ratio <= 1:
            return {**common, 'state': 'outside-assumed-domain', 'reason': 'The measured timing amplitude exceeds this Hill-limited single-moon alignment domain.', 'scan': []}
        minimum = max(minimum, 1/(ratio-1)); physical_bound = True
    if minimum >= maximum:
        return {**common, 'state': 'outside-assumed-domain', 'reason': 'The measured timing amplitude requires a mass ratio outside the tested range.', 'scan': []}
    ratios = np.geomspace(minimum, maximum, trials)
    output = []; best = None
    for index, ratio in enumerate(ratios):
        xx = xy = 0.; participating = 0; weighted_cadences = 0.
        predictions = []
        for record in records:
            event = record['event']; i = lookup[(event['sector'], event['cycle'])]
            center = barycentre[i]-(mids[i]-barycentre[i])/ratio
            sigma = np.sqrt(max(0., variance[i]+(errors[i]**2-variance[i])/ratio**2))
            sigma = max(sigma, 1e-10)
            relative = record['time']-center
            template = np.zeros(len(relative))
            for shift in np.linspace(-.4, .4, 5)*record['exposure']:
                template += (ndtr((relative+shift+record['duration']/2)/sigma)-
                             ndtr((relative+shift-record['duration']/2)/sigma))/5
            weight = 1/record['error']**2
            centred = template-np.sum(weight*template)/np.sum(weight)
            information = float(np.sum(weight*centred**2))
            if np.sum(template) < 2 or information <= 1e-8:
                continue
            xx += information; xy += float(np.sum(weight*centred*record['flux']))
            participating += 1; weighted_cadences += float(np.sum(template))
            predictions.append((record, center, template))
        if participating < 3 or xx <= 0:
            continue
        depth = max(0., -xy/xx); score = depth**2*xx
        row = [float(ratio), float(score), float(depth*1e6), float(1/np.sqrt(xx)*1e6), participating, weighted_cadences]
        output.append(row)
        if best is None or score > best[0][1]:
            best = (row, predictions)
        if index % 16 == 0:
            emit({'stage': 'origami', 'completed': index, 'total': trials, 'unit': 'mass ratios',
                  'progress': 100*index/trials, 'message': 'Aligning possible moon transits'})
    if best is None:
        return {**common, 'state': 'insufficient-unmasked-coverage', 'reason': 'The predicted moon windows have too little retained photometry.', 'scan': output}
    row, predictions = best; pieces = []; alignment = []
    for record, center, template in predictions:
        weight = 1/record['error']**2
        offset = np.sum(weight*(record['flux']+row[2]/1e6*template))/np.sum(weight)
        pieces.append(((record['time']-center)/record['duration'], record['flux']-offset, record['error']))
        event = record['event']
        alignment.append({'sector': event['sector'], 'cycle': event['cycle'], 'moon_midpoint_btjd': float(center),
                          'planet_midpoint_btjd': event['midpoint_btjd']})
    return {**common, 'state': 'screened', 'scan': output,
        'columns': ['mass_ratio', 'delta_chi2', 'depth_ppm', 'depth_error_ppm', 'transits', 'effective_cadences'],
        'mass_ratio_bounds': [minimum, maximum], 'hill_amplitude_bound': physical_bound,
        'best': dict(zip(('mass_ratio','delta_chi2','depth_ppm','depth_error_ppm','transits','effective_cadences'), row)),
        'fold': binned(pieces), 'alignment': alignment[::max(1,math.ceil(len(alignment)/512))],
        'alignment_events':len(alignment),'alignment_sampled':len(alignment)>512,
        'alignment_rule':'moon_midpoint = shared linear ephemeris - measured planetary O-C / mass_ratio; full midpoints are retained in measurement runs.',
        'scope': 'Conditional moon alignment; the scan does not establish that timing variations are caused by a moon.'}
