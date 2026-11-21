from types import SimpleNamespace

import numpy as np

from app.exotic_baseline import likelihood_baseline


def test_profiled_baseline_and_uncertainty_use_joint_posterior():
    # With a frozen X, slope and normalization trade off exactly. Check the
    # reported scale at the best point and its spread over *paired* samples.
    x = np.full(7, 1.0069)
    shape = np.array([0., .5, 1., 1., 1., .5, 0.])
    data = 1.2 * (1. - .02 * shape)
    def transit(times, params):
        return 1. - params["depth"] * times
    old = object()
    engine = SimpleNamespace(mc_a1=old, transit=transit)
    params = {"depth": .02, "a2": -1.33}
    fit = SimpleNamespace(time=shape, bounds={"depth": [0., .1], "a2": [-3., 3.]},
                          parameters=params, results={"weighted_samples": {
                              "points": [[.02, -1.33], [.04, .8]], "weights": [.75, .25]}})
    with likelihood_baseline(engine, fit):
        a1, unc = engine.mc_a1(-1.33, 1.73, transit(shape, params), x, data)
    scale0 = 1.2 / np.exp(-1.33 * x[0])
    scale1 = np.median(data / (1 - .04 * shape)) / np.exp(.8 * x[0])
    np.testing.assert_allclose((a1, unc), (scale0, np.sqrt(.75*.25)*abs(scale1-scale0)))
    np.testing.assert_allclose(data / (a1 * np.exp(-1.33*x)), transit(shape, params))
    assert engine.mc_a1 is old


def test_serialized_report_crosscheck_and_legacy_offset(tmp_path):
    import pytest
    from app.exotic_baseline import validate_export

    curve_path = tmp_path / "curve.csv"
    t = 2455524.39 + np.arange(5) / 1000
    transit = np.array([1., .985, .98, .985, 1.])
    # The normalized median must hold even for a partial transit.
    flux = transit * [1.001, .999, 1., 1.002, .998]
    correction = np.linspace(.98, 1.02, 5)
    err = np.full(5, .0048)
    curve = np.column_stack([t, np.arange(5)/100., flux, err, transit, correction])
    report = np.column_stack([t, flux*correction, err*correction, np.linspace(1, 2, 5), correction])
    report[:, 0] = np.round(report[:, 0], 8)
    report[:, 1:] = np.round(report[:, 1:], 7)
    np.savetxt(curve_path, curve, delimiter=",")
    validate_export(curve_path, report, profiled=True)
    report[1, 4] += .005
    with pytest.raises(ValueError, match="AAVSO report"):
        validate_export(curve_path, report, profiled=True)
    curve[:, 2] /= 1.027
    np.savetxt(curve_path, curve, delimiter=",")
    with pytest.raises(ValueError, match="baseline"):
        validate_export(curve_path, report, profiled=True)
    with pytest.raises(ValueError, match="same side"):
        validate_export(curve_path, report, profiled=False)
