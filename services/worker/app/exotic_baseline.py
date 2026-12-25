"""export profiled flux scale from exotic"""
from contextlib import contextmanager

import numpy as np


def profile_scale(flux, transit, airmass, slope):
    #nuisance parameter from fit_nested loglike
    return np.median(flux / (transit * np.exp(slope * airmass)))


@contextmanager
def likelihood_baseline(elca, fit):
    original = elca.mc_a1

    def from_fit(slope, slope_error, transit, airmass, data, n=10000):
        #keep later draws on original random stream
        np.random.normal(slope, slope_error, n)
        scale = profile_scale(data, transit, airmass, slope)
        #a1 profiled, propagate its spread
        posterior = fit.results["weighted_samples"]
        weights = np.asarray(posterior["weights"])
        keep = weights > 0
        weights = weights[keep]
        parameters = fit.parameters.copy()
        scales = []
        for point in np.asarray(posterior["points"])[keep]:
            parameters.update(zip(fit.bounds, point))
            curve = elca.transit(fit.time, parameters)
            scales.append(profile_scale(data, curve, airmass, parameters.get("a2", 0)))
        scales = np.asarray(scales)
        mean = np.average(scales, weights=weights)
        spread = np.sqrt(np.average((scales - mean) ** 2, weights=weights))
        if not (np.isfinite(scale) and scale > 0 and np.isfinite(spread)):
            raise ValueError("Could not recover the flux normalization of the fitted transit.")
        return scale, spread

    elca.mc_a1 = from_fit
    try:
        yield
    finally:
        elca.mc_a1 = original


def validate_export(curve_path, report_rows, *, profiled):
    """check curve against serialized aavso rows"""
    if curve_path is None:
        if profiled:
            raise ValueError("The final fitted time series is missing.")
        return
    curve = np.loadtxt(curve_path, delimiter=",", ndmin=2)
    if curve.shape != (len(report_rows), 6) or not np.isfinite(curve).all():
        raise ValueError("The saved curve and report need matching finite measurements.")
    times, _, flux, err, transit, correction = curve.T
    if np.any(transit <= 0) or np.any(correction <= 0):
        raise ValueError("The saved transit model or flux correction is invalid.")
    ratio = flux / transit
    if profiled:
        if not np.isclose(np.median(ratio), 1., atol=1e-12, rtol=0):
            raise ValueError("The exported light curve disagrees with the fitted baseline.")
    elif np.max(ratio) < 1 - 1e-12 or np.min(ratio) > 1 + 1e-12:
        #old mc_a1 skipped median identity
        raise ValueError("Every measurement is on the same side of the exported model. Reduce the original frames again before submitting.")
    if profiled:
        report = np.asarray(report_rows)
        #exotic rounds times 8, flux 7
        if (report.shape != (len(times), 5)
                or not np.allclose(times, report[:, 0], rtol=0, atol=5.5e-9)
                or not np.allclose(np.column_stack((flux * correction, err * correction, correction)),
                                   report[:, [1, 2, 4]], rtol=2e-15, atol=5.1e-8)):
            raise ValueError("The AAVSO report and the fitted light curve disagree.")
