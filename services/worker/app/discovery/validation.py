"""Exposure-integrated physical fits for review; never automatic validation."""
from __future__ import annotations

import numpy as np


def fit_physical_transit(data, candidate, star, companions=()):
    from .timing_refinement import companion_candidates
    companions = companion_candidates(companions, candidate)
    from .science import candidate_mask, phase
    from .reports import stellar_inputs, json_numbers
    from scipy.optimize import least_squares
    import batman
    output = {'status': 'unresolved', 'validated': False, 'method': 'batman circular quadratic limb-darkened transit; SciPy bounded least squares',
              'assumptions': ['circular orbit', 'fixed period', 'stellar density fixed to catalog mass/radius',
                              'limb darkening fixed to stellar inputs', 'no dilution correction', 'independent flux uncertainties'],
              'interpretation': 'Conditional physical model, not a false-positive probability. Stellar errors, eccentricity, dilution and unresolved companions require further validation.'}
    try:
        stellar = stellar_inputs(star)
    except (ValueError, TypeError):
        stellar = None
    if stellar is None:
        return {**output, 'reason': 'Required stellar mass/radius/temperature/gravity unavailable'}
    t, f, e, sectors = (np.asarray(data[k]) for k in ('time_btjd', 'detrended_normalized', 'flux_error', 'sector'))
    use = np.isfinite(t) & np.isfinite(f) & np.isfinite(e) & (e > 0)
    use &= ~candidate_mask(t, companions, exclude_rank=candidate['rank'])
    period, epoch = candidate['period_days'], candidate['epoch_btjd']
    duration = candidate['duration_hours'] / 24
    use &= abs(phase(t, period, epoch)) < min(period / 2, duration * 3)
    if use.sum() < 40:
        return {**output, 'reason': 'Too few uncontaminated local cadences for a physical fit'}
    # Solar-unit Kepler relation, derived from G, M_sun, R_sun and seconds/day.
    from astropy.constants import G, M_sun, R_sun
    a = ((G.value * M_sun.value * stellar['mass'] * (period * 86400)**2 / (4 * np.pi**2))**(1/3) /
         (R_sun.value * stellar['rad']))
    if not np.isfinite(a) or a <= 1:
        return {**output, 'reason': 'Stellar prior places the orbit within the star'}
    exposure = {}
    for sector in np.unique(sectors):
        stamps = np.sort(np.unique(t[sectors == sector]))
        exposure[int(sector)] = float(np.median(np.diff(stamps))) if len(stamps) > 1 else 2 / 1440
    t, f, e, sectors = (arr[use] for arr in (t, f, e, sectors))
    labels, groups = np.unique(sectors, return_inverse=True)
    params = batman.TransitParams()
    params.t0, params.per, params.rp, params.a, params.inc, params.ecc, params.w = epoch, period, .05, a, 90., 0., 90.
    params.u, params.limb_dark = [stellar['u1'], stellar['u2']], 'quadratic'
    models = {int(label): batman.TransitModel(params, t[sectors == label], supersample_factor=7,
                                             exp_time=exposure[int(label)]) for label in labels}
    depth = max(1e-6, (candidate.get('depth_ppm') or 1000) / 1e6)
    initial = [min(.5, np.sqrt(depth)), .3, 0.] + [1.] * len(labels)
    def residual(q):
        params.rp, params.inc, params.t0 = q[0], np.degrees(np.arccos(min(.999, q[1] / a))), epoch + q[2]
        prediction = np.empty(len(t))
        for i, sector in enumerate(labels):
            mask = sectors == sector
            prediction[mask] = models[int(sector)].light_curve(params) + q[3 + i] - 1
        return (prediction - f) / e
    try:
        fit = least_squares(residual, initial, bounds=([.0001, 0., -duration] + [.9] * len(labels),
                            [.9, min(1.9, a * .99), duration] + [1.1] * len(labels)), max_nfev=150, x_scale='jac')
        if not fit.success:
            return {**output, 'reason': 'Physical fit did not converge'}
        chi2 = float(fit.fun @ fit.fun)
        covariance = None
        singular = np.linalg.svd(fit.jac, compute_uv=False)
        if singular[-1] > np.finfo(float).eps * max(fit.jac.shape) * singular[0] and not np.any(fit.active_mask):
            covariance = np.linalg.inv(fit.jac.T @ fit.jac) * max(1, chi2 / max(1, len(t) - len(fit.x)))
        output.update(status='fitted_for_review', radius_ratio=fit.x[0], impact_parameter=fit.x[1], epoch_btjd=epoch + fit.x[2],
                      a_over_rstar=a, radius_earth=fit.x[0] * stellar['rad'] * 109.076,
                      conditional_covariance=covariance, chi2=chi2, dof=len(t) - len(fit.x),
                      stellar_inputs=stellar, exposure_days=exposure, samples=len(t), supersample_factor=7,
                      validation_status='not_evaluated_source_aware_false_positive_model')
    except (ValueError, np.linalg.LinAlgError) as exc:
        output['reason'] = str(exc)
    return json_numbers(output)


TRICERATOPS_VERSION = '1.0.20'


def source_aware_validation(directory, result, candidate, data, configuration=None, *, target_factory=None):
    """Run the published source-aware model only with explicit, retained inputs.

    The optional engine performs network catalog queries when constructing its
    target. It runs inside the source worker's existing process/time budget.
    We retain every Monte Carlo replicate and scenario table, not only the
    most favorable FPP. No threshold automatically confirms a planet.
    """
    import hashlib
    import importlib.metadata
    import json
    import os
    from pathlib import Path
    from .archive import atomic_json
    from .science import phase, candidate_mask
    from .reports import json_numbers
    directory = Path(directory)
    if configuration is None:
        config_path = os.environ.get('DISCOVERY_TRICERATOPS_CONFIG')
        try:
            configuration = json.loads(Path(config_path).read_text()) if config_path else {}
        except (OSError, ValueError) as exc:
            return {'status': 'unresolved', 'validated': False, 'reason': 'Invalid validation configuration: ' + str(exc)}
    config = dict(configuration)
    outcome = {'status': 'unresolved', 'validated': False, 'engine': 'TRICERATOPS', 'engine_version_required': TRICERATOPS_VERSION,
               'reference': 'https://doi.org/10.3847/1538-3881/abc6af',
               'interpretation': 'Conditional source-aware scenario probabilities, not confirmation. Monte Carlo variation, priors, source completeness and unmodeled false positives require scientific review.'}
    names = data.dtype.names if data is not None and hasattr(data, 'dtype') else ()
    data_sectors = set(int(s) for s in np.unique(data['sector'])) if names and 'sector' in names else set()
    products = sorted([p for p in result.get('products', []) if int(p['sector']) in data_sectors], key=lambda p:p['sector'])
    apertures = [p.get('aperture_pixels') for p in products]
    required = []
    if not config.get('enabled'):
        required.append('Enable the optional validation engine with an explicit configuration')
    if config.get('prior_mode') not in {'published', 'flat'}:
        required.append('Declare published or flat priors')
    if str(config.get('target_tic', '')) != str(result['tic']):
        required.append('Target-specific configuration with matching target_tic')
    sky = config.get('trilegal_sky_region') or {}
    star = result.get('star') or {}
    try:
        from astropy.coordinates import SkyCoord
        import astropy.units as units
        region = SkyCoord(float(sky['ra_degrees'])*units.deg, float(sky['dec_degrees'])*units.deg)
        position = SkyCoord(float(star['ra'])*units.deg, float(star['dec'])*units.deg)
        radius = float(sky['radius_degrees'])
        if not 0 < radius <= 5 or region.separation(position).deg > radius:
            raise ValueError('Target outside simulation sky region')
        if sky.get('coordinate_frame') != 'ICRS':
            raise ValueError('Unspecified simulation coordinate frame')
    except (KeyError, TypeError, ValueError):
        required.append('Declared ICRS TRILEGAL sky region containing this target (ra_degrees, dec_degrees, radius_degrees)')
    if not products or any(not aperture for aperture in apertures):
        required.append('Verified physical CCD extraction aperture for every input sector')
    if candidate.get('source_attribution', {}).get('gaia_status') != 'checked':
        required.append('Complete retained Gaia neighbor query')
    trilegal = Path(config['trilegal_file']) if config.get('trilegal_file') else None
    if trilegal is None or not trilegal.is_file():
        required.append('Retained TRILEGAL background-star simulation')
    elif hashlib.sha256(trilegal.read_bytes()).hexdigest() != config.get('trilegal_sha256'):
        required.append('Matching SHA-256 for the declared TRILEGAL simulation')
    if not config.get('source_completeness_reviewed'):
        required.append('Review Gaia/TIC reconciliation and any unresolved companions or contrast-curve constraints')
    # Optional contrast curve carries a hash and filter, never a presumed
    # exclusion of unresolved companions when no follow-up exists.
    contrast = Path(config['contrast_curve_file']) if config.get('contrast_curve_file') else None
    if contrast is not None and (not contrast.is_file() or hashlib.sha256(contrast.read_bytes()).hexdigest() != config.get('contrast_curve_sha256')):
        required.append('Matching retained high-resolution imaging contrast curve')
    try:
        version = importlib.metadata.version('triceratops') if target_factory is None else TRICERATOPS_VERSION
        if version != TRICERATOPS_VERSION:
            required.append(f'Pinned triceratops=={TRICERATOPS_VERSION}; found {version}')
    except importlib.metadata.PackageNotFoundError:
        required.append(f'Install optional triceratops=={TRICERATOPS_VERSION} science environment')
    depth = (candidate.get('depth_ppm') or 0) / 1e6
    if not 0 < depth < 1:
        required.append('Finite positive fractional transit depth')
    request = {**outcome, 'tic': result['tic'], 'rank': candidate['rank'], 'period_days': candidate['period_days'],
               'epoch_btjd': candidate['epoch_btjd'], 'fractional_depth': depth, 'requirements': required,
               'input_products': products, 'configuration': config, 'analysis_lane': candidate.get('analysis_lane')}
    atomic_json(directory / f'validation-{result["tic"]}-{candidate["rank"]}-request.json', request)
    if required:
        return {**outcome, 'requirements': required}
    # Retain the verified model inputs with the job; source-machine absolute
    # paths alone would make exported scientific evidence non-reproducible.
    retained = {}
    for label, original in [('trilegal', trilegal), ('contrast', contrast)]:
        if original is not None:
            content = original.read_bytes()
            retained_path = directory / f'validation-{result["tic"]}-{candidate["rank"]}-{label}{original.suffix}'
            retained_path.write_bytes(content)
            retained[label] = {'file': retained_path.name, 'sha256': hashlib.sha256(content).hexdigest()}
            if label == 'trilegal':
                trilegal = retained_path
            else:
                contrast = retained_path
    request['retained_model_inputs'] = retained
    atomic_json(directory / f'validation-{result["tic"]}-{candidate["rank"]}-request.json', request)
    try:
        draws, repeats = int(config.get('draws', 1000000)), int(config.get('repeats', 3))
    except (ValueError, TypeError):
        return {**outcome, 'requirements': ['Integer draws and repeats are required']}
    if not 10000 <= draws <= 2000000 or not 3 <= repeats <= 10:
        return {**outcome, 'requirements': ['Use 10,000–2,000,000 draws and 3–10 independent Monte Carlo repeats']}
    try:
        seeds = [int(s) for s in (config.get('seeds') or [817 + i * 7919 for i in range(repeats)])]
    except (TypeError, ValueError):
        return {**outcome, 'requirements': ['One distinct integer random seed per independent repeat']}
    if len(seeds) != repeats or len(set(seeds)) != repeats or any(not 0 <= s < 2**32 for s in seeds):
        return {**outcome, 'requirements': ['One distinct random seed in [0,2**32) per independent repeat']}
    t, f, e = (np.asarray(data[k]) for k in ('time_btjd', 'detrended_normalized', 'flux_error'))
    use = np.isfinite(t) & np.isfinite(f) & np.isfinite(e) & (e > 0)
    from .timing_refinement import companion_candidates
    use &= ~candidate_mask(t, companion_candidates(result['candidates'], candidate), exclude_rank=candidate['rank'])
    ph = phase(t, candidate['period_days'], candidate['epoch_btjd'])
    half = min(candidate['period_days'] / 2, candidate['duration_hours'] / 8)
    use &= abs(ph) < half
    edges = np.linspace(-half, half, 101)
    folded = []
    for low, high in zip(edges[:-1], edges[1:]):
        chosen = use & (ph >= low) & (ph < high)
        if chosen.sum():
            weights = 1/e[chosen]**2
            folded.append([np.average(ph[chosen],weights=weights), np.average(f[chosen],weights=weights), np.sqrt(1/weights.sum())])
    if len(folded) < 30:
        return {**outcome, 'requirements': ['At least 30 populated phase bins around the event']}
    folded = np.asarray(folded)
    exposure = [float(p.get('cadence_seconds') or 0)/86400 for p in products]
    if not all(x > 0 for x in exposure) or max(exposure)/min(exposure) > 1.1:
        return {**outcome, 'requirements': ['A common known exposure time; mixed-cadence validation requires a model supporting separate integration kernels']}
    from .cadence import write_table
    cadence = write_table(directory / f'validation-{result["tic"]}-{candidate["rank"]}-fold.npz',
                          ['phase_days','flux','flux_error'],folded, {'exposure_days': exposure[0]})
    try:
        if target_factory is None:
            from triceratops.triceratops import target as target_factory
        from .network import global_slot
        # The external constructor performs its own archive/catalog requests.
        # Reserve one shared slot around that network-bearing initialization.
        with global_slot():
            target = target_factory(ID=int(result['tic']), sectors=np.array([p['sector'] for p in products]),
                                    trilegal_fname=str(trilegal), lightkurve_cache_dir=str(directory / 'triceratops-cache'))
        target.calc_depths(tdepth=depth, all_ap_pixels=[np.asarray(a) for a in apertures])
        stars = target.stars.to_csv(index=False).encode()
        star_file = directory / f'validation-{result["tic"]}-{candidate["rank"]}-stars.csv'
        star_file.write_bytes(stars)
        replicates = []
        previous_rng = np.random.get_state()
        try:
            for index, seed in enumerate(seeds):
                np.random.seed(int(seed))
                target.calc_probs(time=folded[:,0], flux_0=folded[:,1], flux_err_0=float(np.max(folded[:,2])),
                    P_orb=candidate['period_days'], contrast_curve_file=str(contrast) if contrast else None,
                    filt=config.get('contrast_filter','TESS'), N=draws, parallel=False, drop_scenario=[], verbose=0,
                    flatpriors=config['prior_mode']=='flat', exptime=exposure[0], nsamples=20)
                values = [float(target.FPP), float(target.NFPP)]
                if not all(np.isfinite(v) and 0 <= v <= 1 for v in values):
                    raise ValueError('Engine returned invalid scenario probabilities')
                probabilities = target.probs.to_dict(orient='records')
                replicates.append({'seed':int(seed),'FPP':values[0],'NFPP':values[1],'scenarios':probabilities})
                atomic_json(directory / f'validation-{result["tic"]}-{candidate["rank"]}-replicates.json',
                            json_numbers({'completed': len(replicates), 'requested': repeats, 'replicates': replicates}))
        finally:
            np.random.set_state(previous_rng)
        value = {**outcome,'status':'computed_for_review','engine_version':TRICERATOPS_VERSION,'replicates':replicates,
                 'FPP_mean':float(np.mean([r['FPP'] for r in replicates])), 'FPP_std':float(np.std([r['FPP'] for r in replicates],ddof=1)),
                 'NFPP_mean':float(np.mean([r['NFPP'] for r in replicates])), 'NFPP_std':float(np.std([r['NFPP'] for r in replicates],ddof=1)),
                 'source_table_sha256':hashlib.sha256(stars).hexdigest(),'cadence_evidence':cadence,'retained_model_inputs':retained,
                 'flux_error_policy':'Maximum phase-bin uncertainty supplied to the scalar-error engine; deliberately conservative, not a heteroskedastic likelihood',
                 'draws_per_repeat':draws,'priors':config['prior_mode'],'dropped_scenarios':[]}
        value=json_numbers(value)
        atomic_json(directory / f'validation-{result["tic"]}-{candidate["rank"]}.json',value)
        return value
    except (ImportError,ValueError,RuntimeError,KeyError,OSError) as exc:
        return {**outcome,'reason':'Source-aware model could not complete: '+str(exc)}
