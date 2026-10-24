"""Guarded compatibility fixes for the pinned released RAVEN runner.

Run both requested classifiers and integrate the existing occurrence model
exactly. Features, model weights, occurrence rates, thresholds and posterior
formulas stay fixed. The optional integral corrects numerical quadrature error.
"""
from pathlib import Path
import hashlib,inspect,textwrap

SOURCE_SHA256='1e342303487187124f923fb84b5ae3d7e6de8116075bba77b23b3029cca1c416'
PRIOR_SOURCE_SHA256='05ec47b377c02c48be54dad9ebe3f8a5e20a4449d2667dad509ec1cc97a403ea'
OCCURRENCE_TABLE_SHA256='89e01b5336b12f5506afc6fe244d4bef091b39cf0cdfe8c345a96fd3c4671a59'

def install(module):
    path=Path(module.__file__)
    if hashlib.sha256(path.read_bytes()).hexdigest()!=SOURCE_SHA256:
        raise ValueError('RAVEN classifier source differs from the audited release')
    original=textwrap.dedent(inspect.getsource(module.Classify.run_scenario_classification))
    old="""elif clf == 'xgb':
            # Set the model file name
            model_file = f'{sim1}-{sim2}{self.model_suffix}_{clf}.json'
            # Load the model
            model = load_trained_XGB(self.model_loc / model_file)
            # Compute the ML posterior probabilities for the scenario
            clf_scenario_probs = model.predict_proba(clf_features)[:,1]"""
    new=old.replace("elif clf == 'xgb':", "elif clf == 'XGB':").replace('model.predict_proba(clf_features)', 'model.predict_proba(features)')
    new+="\n        else:\n            raise ValueError(f'Unsupported classifier: {clf}')"
    if original.count(old)!=1:
        raise ValueError('Unrecognized RAVEN classifier dispatch')
    patched=original.replace(old,new)
    namespace={}
    exec(compile(patched, '<audited-raven-dispatch-fix>', 'exec'),module.__dict__,namespace)
    module.Classify.run_scenario_classification=namespace['run_scenario_classification']
    return {'source_sha256':SOURCE_SHA256,'patched_function_sha256':hashlib.sha256(patched.encode()).hexdigest()}


def install_prior_integral(module):
    """Integrate the released piecewise constant prior without quadrature error.

The release defines occurrence density per logarithmic radius/period cell.
Overlap fractions therefore give its exact rectangular integral. Stellar
arguments are retained for API compatibility; the native integrand also ignores
them. No occurrence rates, limits, detection factors or model scores change.
"""
    import numpy as np
    path = Path(module.__file__)
    table_path = path.with_name('hsu19_occrates.txt')
    if (hashlib.sha256(path.read_bytes()).hexdigest() != PRIOR_SOURCE_SHA256
            or hashlib.sha256(table_path.read_bytes()).hexdigest() != OCCURRENCE_TABLE_SHA256):
        raise ValueError('RAVEN prior source or occurrence table differs from the audited release')
    rates = np.genfromtxt(table_path, delimiter=',')
    radius_edges = np.array([.5, .75, 1., 1.25, 1.5, 1.75, 2., 2.5, 3., 4., 6., 8., 12., 16.])
    period_edges = np.array([.5, 1., 2., 4., 8., 16., 32., 64., 128., 256., 500.])
    if rates.shape != (13, 10) or not np.isfinite(rates).all() or np.any(rates < 0):
        raise ValueError('Invalid published occurrence table')

    def fractions(bounds, edges):
        if (len(bounds) != 2 or not np.isfinite(bounds).all()
                or not edges[0] <= bounds[0] <= bounds[1] <= edges[-1]):
            raise ValueError('Integration bounds are outside the published occurrence table')
        lo, hi = np.log(bounds)
        bins = np.log(edges)
        return np.maximum(0., np.minimum(bins[1:], hi) - np.maximum(bins[:-1], lo)) / np.diff(bins)

    def exact_planet_prior(periodrange=(1.58, 27.), radiusrange=(2., 12.), r1=1., m1=1., mp=0.):
        period_fraction = fractions(periodrange, period_edges)
        radius_fraction = fractions(radiusrange, radius_edges)
        return float(np.sum(rates * radius_fraction[:, None] * period_fraction[None, :]))

    module.planet_prior = exact_planet_prior
    return {'source_sha256': PRIOR_SOURCE_SHA256, 'occurrence_table_sha256': OCCURRENCE_TABLE_SHA256,
            'implementation_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'method': 'Exact overlap of published logarithmic radius/period cells'}
