"""Bounded synthetic uncertainty check; conditional on observed sampling/errors.

This is not real-star validation: independent Gaussian noise, model-correct
injections, and the already-selected target window are deliberately optimistic.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', MPLBACKEND='Agg')
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def child(output):
    source = ROOT / 'runtime/discovery-roster-smoke-source-0e73bd0'
    spec = importlib.util.spec_from_file_location('catalog', source / 'scripts/benchmark-discovery-catalog.py')
    catalog = importlib.util.module_from_spec(spec); spec.loader.exec_module(catalog)
    catalog.initialize(source, output, 'coverage', 'current-survey')
    import numpy as np
    from app.discovery import reports
    from leo_vetter import fits
    from leo_vetter.models import TrapezoidModel
    from discovery_integrated_trapezoid import integrated
    plan = json.loads((ROOT / 'runtime/discovery-roster-smoke-20261027/plan.json').read_text())
    host = next(h for h in plan['hosts'] if h['tic'] == '256418577')
    captured = {}
    original = reports.vet_candidate
    def capture(data, candidate, result, **kwargs):
        tlc = original(data, candidate, result, **kwargs)
        if candidate['rank'] == 1:
            captured['tlc'] = tlc
        return tlc
    reports.vet_candidate = capture
    baseline = catalog.run_host(host, output)
    if baseline['state'] != 'complete' or captured.get('tlc') is None:
        raise ValueError('Could not reproduce original photon window')
    tlc = captured['tlc']
    earlier = ROOT / 'runtime/discovery-exposure-integration-20261027/256418577'
    prior = json.loads((earlier / 'integrated.json').read_text())
    metrics = prior['candidates'][0]['vetting']['metrics']
    exposure = json.loads((earlier / 'metadata.json').read_text())['days']
    truth = {k: metrics['trap_' + k] for k in ('per', 'epo', 'dep', 'qtran', 'qin', 'zpt')}
    receipt = {'scope': __doc__, 'seed': 712701, 'trials_per_regime': 32,
               'signed_residual': os.environ.get('EXOPLANET_EXPERIMENT_SIGNED_RESIDUAL') == '1',
               'center_time': os.environ.get('EXOPLANET_EXPERIMENT_CENTER_TIME') == '1',
               'solver': os.environ.get('EXOPLANET_EXPERIMENT_SOLVER', 'leastsq'),
               'profile_epoch': os.environ.get('EXOPLANET_EXPERIMENT_PROFILE_EPOCH') == '1',
               'truth': truth, 'exposure_days': exposure, 'input_sha256': host['input_sha256'],
               'fit_window_samples': int(tlc.fit_tran.sum()),
               'observed_photometry_sha256': hashlib.sha256(np.column_stack([tlc.time, tlc.flux, tlc.flux_err]).tobytes()).hexdigest(),
               'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
               'model_sha256': hashlib.sha256((ROOT / 'scripts/discovery_integrated_trapezoid.py').read_bytes()).hexdigest()}
    catalog.write(output / 'plan.json', receipt)
    TrapezoidModel.model = lambda self, params, times: integrated(params, times, exposure)
    if receipt['signed_residual']:
        TrapezoidModel.residual = lambda self, params, times, flux, error: (flux - self.model(params, times)) / error
    if receipt['solver'] == 'least_squares':
        minimize = fits.minimize
        fits.minimize = lambda function, params, **kwargs: minimize(function, params, method='least_squares',
                                                                   x_scale='jac', max_nfev=1000, **kwargs)
    elif receipt['solver'] != 'leastsq':
        raise ValueError('Unsupported experimental solver')
    rng = np.random.default_rng(receipt['seed'])
    with (output / 'trials.jsonl').open('w') as stream:
        for regime, ingress in [('unresolved', truth['qin']), ('resolved', .2)]:
            values = {**truth, 'qin': ingress}
            model = TrapezoidModel(**values)
            noiseless = integrated(model.params, tlc.time, exposure)
            for index in range(receipt['trials_per_regime']):
                # Identical observed windows; original search estimates initialize
                # each fit. Only generated flux replaces the observed values.
                synthetic = SimpleNamespace(**{k: getattr(tlc, k) for k in
                    ('tic', 'planetno', 'per', 'epo', 'dep', 'qtran', 'zpt', 'time', 'flux_err', 'fit_tran')},
                    flux=noiseless + rng.normal(size=len(noiseless)) * tlc.flux_err, metrics={})
                origin = tlc.epo if receipt['center_time'] else 0.
                synthetic.time = synthetic.time - origin
                synthetic.epo -= origin
                fits.trapezoid(synthetic)
                if synthetic.metrics.get('trap_epo') is not None:
                    synthetic.metrics['trap_epo'] += origin
                record = {'regime': regime, 'trial': index, 'parameters': {}}
                for key, value in values.items():
                    fitted, error = synthetic.metrics.get('trap_' + key), synthetic.metrics.get('trap_' + key + '_err')
                    finite = error is not None and np.isfinite(error) and error > 0 and np.isfinite(fitted)
                    record['parameters'][key] = {'value': fitted, 'stderr': error,
                        'finite': bool(finite), 'covers_truth_1sigma': bool(finite and abs(fitted-value) <= error)}
                mask = synthetic.fit_tran
                record['true_chisqr'] = float(np.sum(((synthetic.flux[mask] - noiseless[mask]) / synthetic.flux_err[mask])**2))
                fitted_values = {k: record['parameters'][k]['value'] for k in values}
                if all(v is not None and np.isfinite(v) for v in fitted_values.values()):
                    fit_model = TrapezoidModel(**fitted_values)
                    fitted_flux = integrated(fit_model.params, tlc.time[mask], exposure)
                    record['fitted_chisqr'] = float(np.sum(((synthetic.flux[mask] - fitted_flux) / synthetic.flux_err[mask])**2))
                    if receipt['profile_epoch']:
                        from lmfit import minimize
                        # Fixed true epoch is used only to test interval coverage.
                        # This is not a blind optimizer or an alert decision.
                        fixed, released = [], []
                        for ingress_start in (fitted_values['qin'], .1, .25, .4):
                            params = TrapezoidModel(**{**fitted_values, 'epo': values['epo']-origin,
                                                      'qin': ingress_start}).params
                            params['per'].set(min=.9*tlc.per, max=1.1*tlc.per)
                            params['epo'].set(vary=False)
                            args = (synthetic.time[mask], synthetic.flux[mask], synthetic.flux_err[mask])
                            fit = minimize(model.residual, params, args=args, method='least_squares',
                                           x_scale='jac', max_nfev=300)
                            if fit.success and np.isfinite(fit.chisqr):
                                fixed.append(float(fit.chisqr))
                                params = fit.params.copy()
                                params['epo'].set(vary=True, min=tlc.epo-origin-.1*tlc.per,
                                                  max=tlc.epo-origin+.1*tlc.per)
                                free = minimize(model.residual, params, args=args, method='least_squares',
                                                x_scale='jac', max_nfev=300)
                                if free.success and np.isfinite(free.chisqr):
                                    released.append(float(free.chisqr))
                        if fixed:
                            minimum = min([record['fitted_chisqr'], *released])
                            delta = min(fixed) - minimum
                            record['epoch_profile'] = {'fixed_successes': len(fixed),
                                'released_successes': len(released), 'fixed_chisqr': min(fixed),
                                'free_chisqr': minimum, 'delta_chisqr': delta,
                                'truth_in_delta1_set': bool(delta <= 1),
                                'improvement_over_original_chisqr': record['fitted_chisqr']-minimum}
                        else:
                            record['epoch_profile'] = {'state': 'unavailable'}
                stream.write(json.dumps(reports.json_numbers(record), allow_nan=False) + '\n'); stream.flush()


if __name__ == '__main__':
    output = Path(sys.argv[1]).resolve()
    if len(sys.argv) > 2:
        child(output)
    else:
        output.mkdir(parents=True, exist_ok=False)
        started = time.monotonic()
        with (output / 'run.log').open('w') as log:
            try:
                process = subprocess.run([sys.executable, __file__, str(output), '--child'],
                                         stdout=log, stderr=subprocess.STDOUT, timeout=90)
                state = 'completed' if process.returncode == 0 else 'failed'
            except subprocess.TimeoutExpired:
                state = 'timeout'
        for path in (output / 'runtime', output / 'working'):
            shutil.rmtree(path, ignore_errors=True)
        receipt = {'state': state, 'wall_seconds': time.monotonic()-started, 'wall_limit_seconds': 90}
        (output / 'execution.json').write_text(json.dumps(receipt, indent=2) + '\n')
        print(json.dumps(receipt))
