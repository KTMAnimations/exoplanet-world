"""Experimental fixed SHO noise model informed by Fukui et al. (2021).

Use the released celerite2 SHOTerm with Q=1 and independent sector parameters.
This fast comparison uses maximum likelihood, rather than the paper's posterior
median, and native BLS rather than TLS. It is not a full paper reproduction.
No catalog ephemerides enter this module. Only previously blind proposals may
mask training data. Original photons and reported measurement errors are kept.
"""
import numpy as np
from scipy.optimize import minimize
from celerite2 import GaussianProcess, terms


def sho_trend_model(expected_time, errors, labels, seed_mask):
    expected_time, errors, labels, seed_mask = [np.asarray(a).copy() for a in (expected_time, errors, labels, seed_mask)]
    if any(a.shape != expected_time.shape for a in (errors, labels, seed_mask)):
        raise ValueError('SHO inputs must have the same cadence identity.')
    if np.any(~np.isfinite(errors) | (errors <= 0)):
        raise ValueError('SHO requires finite positive measurement errors.')
    report = {'implementation': 'celerite2.SHOTerm, fixed Q=1, independent sectors',
              'reference': 'https://arxiv.org/abs/2107.05430',
              'scope': __doc__, 'rho_bounds_days': [.5, 40.], 'sectors': [],
              'seed_masked_cadences': int(seed_mask.sum()),
              'uncertainty': 'Conditional trend removal only; measurement uncertainties are unchanged before dividing by the trend. GP hyperparameter/prediction uncertainty is not propagated into a planet probability.'}
    cached = None

    def trend(time, values, sectors, window_days=2., mask=None, **kwargs):
        nonlocal cached
        if not np.array_equal(time, expected_time) or not np.array_equal(sectors, labels):
            raise ValueError('SHO inputs changed their cadence identity.')
        if cached is not None:
            return cached
        masked = seed_mask | (np.asarray(mask, dtype=bool) if mask is not None else False)
        result = np.empty(len(time))
        for sector in np.unique(labels):
            selected = labels == sector
            use = selected & ~masked & np.isfinite(values)
            t, y, e = time[use], values[use], errors[use]
            if len(t) < 200 or np.any(np.diff(t) <= 0):
                raise ValueError('SHO needs at least 200 distinct ordered unmasked cadences per sector.')
            offset = float(np.median(y))
            scale = max(1e-7, float(np.std(y)))
            bounds = [(np.log(1e-8), np.log(.5)), (np.log(.5), np.log(40.))]

            def model(parameters):
                sigma, rho = np.exp(parameters)
                gp = GaussianProcess(terms.SHOTerm(sigma=sigma, rho=rho, Q=1.), mean=offset)
                gp.compute(t, yerr=e)
                return gp

            def objective(parameters):
                try:
                    value = -model(parameters).log_likelihood(y)
                    return value if np.isfinite(value) else 1e100
                except (ValueError, np.linalg.LinAlgError):
                    return 1e100

            trials = [minimize(objective, [np.log(min(.49, scale)), np.log(rho)], method='L-BFGS-B',
                               bounds=bounds, options={'maxiter': 100, 'ftol': 1e-10}) for rho in (1., 10.)]
            successful = [fit for fit in trials if fit.success and np.isfinite(fit.fun) and fit.fun < 1e99]
            if not successful:
                raise ValueError('SHO likelihood optimization failed: ' + '; '.join(str(f.message) for f in trials))
            fit = min(successful, key=lambda item: item.fun)
            baseline = model(fit.x).predict(y, t=time[selected], return_cov=False)
            if np.any(~np.isfinite(baseline) | (baseline <= 0)):
                raise ValueError('SHO produced an invalid conditional trend.')
            result[selected] = baseline
            sigma, rho = np.exp(fit.x)
            report['sectors'].append({'sector': int(sector), 'training_cadences': int(use.sum()),
                'prediction_cadences': int(selected.sum()), 'sigma': float(sigma), 'rho_days': float(rho),
                'negative_log_likelihood': float(fit.fun), 'optimizer_evaluations': int(fit.nfev),
                'near_rho_bound': bool(rho < .5005 or rho > 39.96)})
        cached = result
        return result

    return trend, report
