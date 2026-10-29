"""Bounded Gauss seeds + weighted two-body differential correction.

Corrected implementation of the SSP Gauss workflow: AU, days, heliocentric
ICRS vectors throughout; rotate BOTH output vectors into ecliptic J2000.
This is a preliminary orbit estimator, never a discovery/submission validator.
The same source runs natively and in a browser worker. No file/network I/O.
"""
from __future__ import annotations
import hashlib
import json
import math
import warnings
import itertools
import numpy as np
from scipy.optimize import least_squares

VERSION = 'gauss-local-v2'
MU = 0.0002959122082855911  # Sun GM, AU^3/day^2
C = 173.144632674240       # speed of light, AU/day
ARCSEC = 206264.80624709636
OBLIQUITY = math.radians(23.43929111111111)
ROTATE = np.array([[1., 0., 0.], [0., math.cos(OBLIQUITY), math.sin(OBLIQUITY)],
                   [0., -math.sin(OBLIQUITY), math.cos(OBLIQUITY)]])


class OrbitError(ValueError):
    pass


def directions(ra, dec):
    ra, dec = np.deg2rad(ra), np.deg2rad(dec)
    return np.column_stack((np.cos(ra)*np.cos(dec), np.sin(ra)*np.cos(dec), np.sin(dec)))


def propagate(state, dt):
    """Universal-variable Kepler propagation, including parabolic limits."""
    r0, v0 = np.asarray(state[:3]), np.asarray(state[3:])
    radius = np.linalg.norm(r0); dot = np.dot(r0, v0); root_mu = math.sqrt(MU)
    if radius < .05 or not np.isfinite(state).all():
        raise OrbitError('Invalid heliocentric state')
    alpha = 2/radius - np.dot(v0, v0)/MU
    dt = np.atleast_1d(dt).astype(float)
    chi = root_mu * dt / radius
    for _ in range(80):
        z = alpha*chi**2
        if np.any(z < -2500) or not np.isfinite(z).all():
            raise OrbitError('Propagation diverged')
        cs = np.empty_like(z); ss = np.empty_like(z)
        small = np.abs(z) < 1e-5; positive = z >= 1e-5; negative = z <= -1e-5
        cs[small] = .5-z[small]/24+z[small]**2/720-z[small]**3/40320
        ss[small] = 1/6-z[small]/120+z[small]**2/5040-z[small]**3/362880
        x = np.sqrt(z[positive]); cs[positive] = (1-np.cos(x))/z[positive]; ss[positive] = (x-np.sin(x))/x**3
        x = np.sqrt(-z[negative]); cs[negative] = (1-np.cosh(x))/z[negative]; ss[negative] = (np.sinh(x)-x)/x**3
        f = dot/root_mu*chi**2*cs + (1-alpha*radius)*chi**3*ss + radius*chi-root_mu*dt
        derivative = dot/root_mu*chi*(1-z*ss) + (1-alpha*radius)*chi**2*cs + radius
        step = f/derivative
        if not np.isfinite(step).all(): raise OrbitError('Propagation diverged')
        if np.max(np.abs(step)) < 1e-11: break
        chi -= np.clip(step, -1., 1.)
    else: raise OrbitError('Propagation did not converge')
    lagrange_f = 1-chi**2/radius*cs; lagrange_g = dt-chi**3/root_mu*ss
    return lagrange_f[:, None]*r0 + lagrange_g[:, None]*v0


def predict(state, times, observers, epoch):
    """Astrometric directions: observer at reception, target at emission."""
    dt = np.asarray(times)-epoch
    delay = np.zeros(len(dt))
    for _ in range(12):
        delta = propagate(state, dt-delay)-observers
        distances = np.linalg.norm(delta, axis=1)
        if np.any(distances < 1e-7): raise OrbitError('Observer and target coincide')
        updated = distances/C
        if np.max(np.abs(updated-delay)) < 1e-12: break
        delay = updated
    else: raise OrbitError('Light-time correction did not converge')
    return delta/distances[:, None]


def gauss_seeds(times, los, observers):
    """Retain all positive-distance roots; never choose an arbitrary first root."""
    t1, _, t3 = np.asarray(times)-times[1]; span = t3-t1
    if t1 >= 0 or t3 <= 0: raise OrbitError('Times must be distinct and increasing')
    crosses = np.array([np.cross(los[1], los[2]), np.cross(los[0], los[2]), np.cross(los[0], los[1])])
    determinant = np.dot(los[0], crosses[0])
    if abs(determinant) < 1e-14: return []
    d = observers @ crosses.T
    a = (-d[0, 1]*t3/span+d[1, 1]+d[2, 1]*t1/span)/determinant
    b = (d[0, 1]*(t3*t3-span*span)*t3/span+d[2, 1]*(span*span-t1*t1)*t1/span)/(6*determinant)
    projection = np.dot(observers[1], los[1])
    polynomial = np.zeros(9); polynomial[0] = 1
    polynomial[2] = -(a*a+2*a*projection+np.dot(observers[1], observers[1]))
    polynomial[5] = -2*MU*b*(a+projection); polynomial[8] = -MU*MU*b*b
    seeds = []
    for root in np.roots(polynomial):
        if abs(root.imag) > 1e-7*max(1, abs(root.real)) or not .05 < root.real < 200: continue
        radius = root.real
        f1, f3 = 1-MU*t1*t1/(2*radius**3), 1-MU*t3*t3/(2*radius**3)
        g1, g3 = t1-MU*t1**3/(6*radius**3), t3-MU*t3**3/(6*radius**3)
        denominator = f1*g3-f3*g1
        c1, c3 = g3/denominator, -g1/denominator
        try:
            ranges = np.linalg.solve(np.column_stack((c1*los[0], -los[1], c3*los[2])),
                                     -c1*observers[0]+observers[1]-c3*observers[2])
        except np.linalg.LinAlgError: continue
        if not np.isfinite(ranges).all() or np.any(ranges <= 0): continue
        positions = observers+ranges[:, None]*los
        velocity = (-f3*positions[0]+f1*positions[2])/denominator
        seeds.append(np.r_[positions[1], velocity])
    return seeds


def elements(state):
    r, v = ROTATE @ state[:3], ROTATE @ state[3:]
    radius = np.linalg.norm(r); h = np.cross(r, v); hm = np.linalg.norm(h)
    if hm < 1e-12: raise OrbitError('Radial orbit has undefined elements')
    eccentricity_vector = np.cross(v, h)/MU-r/radius
    eccentricity = np.linalg.norm(eccentricity_vector)
    inverse_a = 2/radius-np.dot(v, v)/MU
    if inverse_a <= 0 or eccentricity >= 1:
        raise OrbitError('Unbound orbit: this preliminary estimator supports elliptical orbits only')
    a = 1/inverse_a; inc = math.acos(np.clip(h[2]/hm, -1, 1))
    node = np.cross([0., 0., 1.], h); nm = np.linalg.norm(node)
    def angle(x, y): return math.degrees(math.atan2(y, x)) % 360
    longitude = angle(node[0], node[1]) if nm > 1e-9*hm else None
    argument = angle(np.dot(node, eccentricity_vector), np.dot(np.cross(node, eccentricity_vector), h)/hm) if longitude is not None and eccentricity > 1e-8 else None
    mean = None
    if eccentricity > 1e-8:
        cos_e = (1-radius/a)/eccentricity
        sin_e = np.dot(r, v)/(math.sqrt(MU*a)*eccentricity)
        anomaly = math.atan2(sin_e, cos_e)
        mean = math.degrees(anomaly-eccentricity*math.sin(anomaly)) % 360
    return {'a_au': float(a), 'e': float(eccentricity), 'i_deg': math.degrees(inc),
            'node_deg': longitude, 'perihelion_deg': argument, 'mean_anomaly_deg': mean,
            'period_days': 2*math.pi*math.sqrt(a**3/MU)}


def element_errors(state, covariance):
    """Local linear errors; the input systematic floor is not calibrated."""
    base = elements(state); errors = {}
    for name, value in base.items():
        if value is None:
            errors[name] = None; continue
        gradient = []
        for column in range(6):
            step = 1e-6 if column < 3 else 1e-8
            plus, minus = state.copy(), state.copy(); plus[column] += step; minus[column] -= step
            high, low = elements(plus)[name], elements(minus)[name]
            if high is None or low is None:
                gradient = []; break
            delta = high-low
            if name in {'node_deg', 'perihelion_deg', 'mean_anomaly_deg'}: delta = (delta+180) % 360-180
            gradient.append(delta/(2*step))
        errors[name] = float(math.sqrt(max(0, np.array(gradient) @ covariance @ gradient))) if gradient else None
    return errors


def fit(times, los, observers, sigma, epoch, seeds):
    ra = np.arctan2(los[:, 1], los[:, 0]); dec = np.arcsin(los[:, 2])
    east = np.column_stack((-np.sin(ra), np.cos(ra), np.zeros(len(ra))))
    north = np.column_stack((-np.cos(ra)*np.sin(dec), -np.sin(ra)*np.sin(dec), np.cos(dec)))
    def residual(scaled):
        state = scaled*np.array([1., 1., 1., .02, .02, .02])
        try:
            predicted = predict(state, times, observers, epoch)
            forward = np.sum(predicted*los, axis=1)
            if np.any(forward <= 0): return np.full(len(times)*2, 1e8)
            return np.column_stack((np.arctan2(np.sum(predicted*east, axis=1), forward),
                                    np.arctan2(np.sum(predicted*north, axis=1), forward))).ravel()*ARCSEC/np.repeat(sigma, 2)
        except (OrbitError, FloatingPointError, ValueError): return np.full(len(times)*2, 1e8)
    solutions = []
    for seed in seeds[:12]:
        solution = least_squares(residual, seed/np.array([1, 1, 1, .02, .02, .02]),
                                 max_nfev=160, xtol=1e-11, ftol=1e-11, gtol=1e-9, diff_step=1e-6)
        state = solution.x*np.array([1, 1, 1, .02, .02, .02])
        if not solution.success or np.max(np.abs(solution.fun)) > 5: continue
        try: orbital = elements(state)
        except OrbitError: continue
        if any(np.linalg.norm(state-other['state']) < 1e-5 for other in solutions): continue
        _, singular, axes = np.linalg.svd(solution.jac, full_matrices=False)
        condition = float(singular[0]/singular[-1]) if singular[-1] > 0 else 1e100
        if condition > 1e7: continue  # Do not let a pseudoinverse hide an unconstrained direction.
        covariance = (axes.T / singular**2) @ axes
        std = np.sqrt(np.maximum(np.diag(covariance), 0))*np.array([1, 1, 1, .02, .02, .02])
        solutions.append({'state': state, 'elements': orbital, 'chi2': float(np.dot(solution.fun, solution.fun)),
                          'condition': condition, 'std': std, 'covariance': covariance*np.outer([1,1,1,.02,.02,.02], [1,1,1,.02,.02,.02]), 'residual': solution.fun.reshape(-1, 2)*sigma[:, None]})
    return sorted(solutions, key=lambda s: s['chi2'])


def observer_states(observations, code):
    """Local, offline ERFA Earth/Sun ephemeris plus topocentric MPC W84 position."""
    from astropy import units as u
    from astropy.coordinates import EarthLocation, get_body_barycentric
    from astropy.time import Time
    from astropy.utils import iers
    if code != 'W84': raise OrbitError('Unsupported observatory; verified observer positions are required')
    iers.conf.auto_download = False
    time = Time([o['mjd_utc'] for o in observations], format='mjd', scale='utc')
    _, status = iers.earth_orientation_table.get().ut1_utc(time, return_status=True)
    if np.any(status < 0): raise OrbitError('Earth-orientation data do not cover these observation times')
    # MPC parallax constants, https://ssp.imcce.fr/webservices/data/displayIAUObsCodes.php
    longitude = math.radians(289.19358); radius = 6378.137
    site = EarthLocation.from_geocentric(radius*.865572*math.cos(longitude),
        radius*.865572*math.sin(longitude), radius*(-.499793), unit=u.km)
    terrestrial, _ = site.get_gcrs_posvel(time)
    earth = get_body_barycentric('earth', time, ephemeris='builtin')
    sun = get_body_barycentric('sun', time, ephemeris='builtin')
    return time.tdb.jd, ((earth-sun).xyz+terrestrial.xyz).to_value(u.au).T


def solve(specification):
    """JSON-safe public entry point. Unknown geometry never becomes an orbit."""
    original = json.dumps(specification, sort_keys=True, separators=(',', ':'), allow_nan=False)
    report = {'version': VERSION, 'input_sha256': hashlib.sha256(original.encode()).hexdigest(),
              'model': 'heliocentric two-body, light-time corrected', 'frame': 'mean ecliptic J2000',
              'ephemeris': 'ERFA builtin Earth/Sun + MPC W84', 'elements': None}
    try:
        observations = specification['observations']
        if specification.get('coordinate_frame') != 'ICRS' or specification.get('time_scale') != 'UTC':
            raise OrbitError('ICRS positions and UTC exposure midpoints are required')
        if not 3 <= len(observations) <= 128: raise OrbitError('Supply 3–128 measured positions')
        observations = sorted(observations, key=lambda o: o['mjd_utc'])
        raw = np.array([[o['mjd_utc'], o['ra'], o['dec'], o['uncertainty_arcsec']] for o in observations], dtype=float)
        if (not np.isfinite(raw).all() or np.any(np.diff(raw[:, 0]) <= 0) or np.ptp(raw[:, 0]) > 60
                or np.any((raw[:, 1] < 0) | (raw[:, 1] >= 360) | (np.abs(raw[:, 2]) >= 89))
                or np.any((raw[:, 3] < .01) | (raw[:, 3] > 10))):
            raise OrbitError('Invalid positions, times or uncertainties; supported arcs span at most 60 days')
        # Group nights by a >=12-hour gap, not a midnight date boundary.
        nights = np.cumsum(np.r_[0, np.diff(raw[:, 0]) >= .5])
        report.update(observations=len(raw), nights=int(nights[-1]+1), span_days=float(np.ptp(raw[:, 0])))
        times, observers = observer_states(observations, specification.get('observatory'))
        report['epoch_jd_tdb'] = float(times[len(times)//2])
        los = directions(raw[:, 1], raw[:, 2]); sigma = np.maximum(raw[:, 3], .3)
        epoch = report['epoch_jd_tdb']
        # Short arcs have an unconstrained range/range rate. Evaluate Gauss
        # geometry locally, but don't expose one arbitrary root as six elements.
        middle = len(times)//2
        seeds = gauss_seeds(times[[0, middle, -1]], los[[0, middle, -1]], observers[[0, middle, -1]])
        report['gauss_roots'] = len(seeds)
        if nights[-1] < 3 or len(raw) < 8:
            return {**report, 'status': 'needs_more_nights', 'message': 'More nights needed',
                    'reason': 'A constrained estimate requires at least eight positions across four nights, including a withheld night.'}
        # Hold out the final complete night before any fitting.
        training = nights < nights[-1]; ids = np.flatnonzero(training)
        if len(ids) < 6 or np.count_nonzero(~training) < 2:
            return {**report, 'status': 'needs_more_nights', 'message': 'More positions needed', 'reason': 'At least six fitting positions and two withheld-night positions are required.'}
        triples = [(ids[0], ids[len(ids)//2], ids[-1])]
        if len(ids) >= 6: triples += [(ids[1], ids[len(ids)//2], ids[-2])]
        seeds = []
        # Use one common epoch for all independent Gauss seed triples.
        epoch = float(times[triples[0][1]]); report['epoch_jd_tdb'] = epoch
        for triple in triples:
            ix = list(triple)
            for state in gauss_seeds(times[ix], los[ix], observers[ix]):
                if abs(times[ix[1]]-epoch) > 1e-10: continue
                seeds.append(state)
        report['gauss_roots'] = len(seeds)
        if not seeds: return {**report, 'status': 'unconstrained', 'message': 'Orbit not constrained', 'reason': 'No physical Gauss seed passed the geometry checks.'}
        candidates = fit(times[training], los[training], observers[training], sigma[training], epoch, seeds)
        if not candidates: return {**report, 'status': 'unconstrained', 'message': 'Orbit not constrained', 'reason': 'No converged elliptical fit passed the residual checks.'}
        best = candidates[0]
        if len(candidates) > 1 and candidates[1]['chi2']-best['chi2'] < 25:
            return {**report, 'status': 'ambiguous', 'message': 'Multiple orbits fit', 'reason': 'Additional observations are required to distinguish Gauss solutions.'}
        predicted = predict(best['state'], times[~training], observers[~training], epoch)
        errors = np.arctan2(np.linalg.norm(np.cross(predicted, los[~training]), axis=1), np.sum(predicted*los[~training], axis=1))*ARCSEC
        report['withheld_night_max_arcsec'] = float(np.max(errors))
        if np.any(errors > np.maximum(1.5, 5*sigma[~training])):
            return {**report, 'status': 'failed_validation', 'message': 'Orbit failed prediction check', 'reason': 'The fit did not predict the withheld night within the declared tolerance.'}
        final = fit(times, los, observers, sigma, epoch, [best['state']])
        if not final: raise OrbitError('Final fit did not converge')
        best = final[0]; report['condition_number'] = best['condition']
        if best['condition'] > 1e7 or np.linalg.norm(best['std'][:3]) > .05*np.linalg.norm(best['state'][:3]) or np.linalg.norm(best['std'][3:]) > .05*np.linalg.norm(best['state'][3:]):
            return {**report, 'status': 'unconstrained', 'message': 'Orbit not constrained', 'reason': 'Range or velocity is too uncertain for an element estimate.'}
        formal = element_errors(best['state'], best['covariance'])
        if formal['a_au'] > .2*best['elements']['a_au'] or formal['e'] > .2:
            return {**report, 'status': 'unconstrained', 'message': 'Orbit not constrained', 'reason': 'Orbital energy or eccentricity is too uncertain.'}
        return {**report, 'formal_element_sigma': formal, 'status': 'preliminary', 'message': 'Preliminary orbit', 'elements': best['elements'],
                'state_icrs_au_au_day': best['state'].tolist(), 'formal_state_sigma': best['std'].tolist(),
                'rms_arcsec': float(np.sqrt(np.mean(np.sum(best['residual']**2, axis=1)))),
                'reason': 'Two-body estimate with a provisional 0.3-arcsecond uncertainty floor; not an MPC validation or discovery confirmation.'}
    except (OrbitError, ValueError, KeyError, TypeError, np.linalg.LinAlgError) as exc:
        return {**report, 'status': 'unavailable', 'message': 'Orbit could not be computed', 'reason': str(exc)}


def solve_with_followup(specification):
    """Test all bounded cross-night hypotheses locally; withhold ambiguous links."""
    groups = specification.get('followup_groups')
    if not groups: return solve(specification)
    base = {key: value for key,value in specification.items() if key != 'followup_groups'}
    report = solve(base)
    if report['status'] == 'unavailable': return report
    if not isinstance(groups, list) or len(groups) > 8:
        return {**report, 'elements': None, 'status': 'unavailable', 'message': 'Additional-night data invalid'}
    choices = []
    for group in groups:
        tracks = group.get('tracks', [])
        if not isinstance(tracks, list) or any(t.get('catalog_status') != 'unmatched' or not t.get('observations') for t in tracks):
            return {**report, 'elements': None, 'status': 'unavailable', 'message': 'Additional-night data invalid'}
        if tracks: choices.append(tracks)
    if len(choices) + report.get('nights', 0) < 4:
        return {**report, 'elements': None, 'status': 'needs_more_nights', 'message': 'More nights needed',
                'reason': 'The searched archive fields did not provide enough additional nights. No cross-night identity has been assumed.'}
    trials = math.prod(len(group) for group in choices)
    if trials > 32:
        return {**report, 'elements': None, 'status': 'ambiguous', 'message': 'Associations need review',
                'reason': 'More than 32 cross-night combinations remain; no subset was silently selected.'}
    accepted = []
    for combination in itertools.product(*choices):
        observations = list(base['observations'])
        for track in combination: observations.extend(track['observations'])
        # Measurement IDs and timestamps must not be double counted across nights.
        stamps = [o['mjd_utc'] for o in observations]
        if len(set(stamps)) != len(stamps): continue
        result = solve({**base, 'observations': observations})
        if result['status'] == 'preliminary':
            accepted.append({**result, 'matched_track_ids': [t['id'] for t in combination],
                             'fit_observations': observations})
    if len(accepted) != 1:
        return {**report, 'elements': None, 'status': 'ambiguous' if accepted else 'failed_validation',
                'message': 'Associations need review' if accepted else 'No validated cross-night link',
                'tested_associations': trials,
                'reason': 'Additional-night candidates did not yield one unique orbit passing the fit and withheld-night prediction checks.'}
    return {**accepted[0], 'tested_associations': trials, 'association_status': 'provisional',
            'search_input_sha256': hashlib.sha256(json.dumps(specification, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()}


def solve_json(encoded):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        return json.dumps(solve_with_followup(json.loads(encoded)), allow_nan=False)
