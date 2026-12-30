import copy
from types import SimpleNamespace
import warnings

import numpy as np
import pytest
from exotic.api import elca

from app.exotic_claret import _candidate_derivative, _candidate_inputs
from app.exotic_transit_cache import ExactTransitModels, PARAMETERS, cached_transit_models


def fixture():
    values = dict(u0=.4, u1=.2, u2=.1, u3=.05, rprs=.1, per=3., ars=12.,
                  ecc=0., inc=88.5, omega=90., tmid=2460641.5, a1=1., a2=0.)
    return np.linspace(values['tmid']-.08, values['tmid']+.08, 60), values


def candidate():
    times, values = fixture()
    return SimpleNamespace(time=times, prior=values, data=np.ones_like(times), dataerr=np.full_like(times, .003),
                           airmass=np.ones_like(times), bounds=dict.fromkeys(("rprs", "tmid", "inc", "a1", "a2")))


def test_jacobian_requires_pinned_order_shape_and_precision():
    trial = candidate()
    assert _candidate_inputs(trial) is not None
    with np.errstate(under="raise"):
        assert _candidate_inputs(trial) is None
    for name, unsupported in (("bounds", dict.fromkeys(reversed(trial.bounds))),
                              ("prior", dict(trial.prior, ecc=np.float32(0))),
                              ("data", trial.data.astype(np.float32)),
                              ("airmass", trial.airmass[:, None]), ("dataerr", trial.dataerr[:-1])):
        assert _candidate_inputs(SimpleNamespace(**dict(vars(trial), **{name: unsupported}))) is None


def test_unsupported_jacobian_reverts_to_scipy_with_original_inputs():
    trial = candidate()
    n = len(trial.time)
    x = np.array([trial.prior[k] for k in trial.bounds])
    args = object(), x, np.ones(n), np.full(5, .001), np.zeros(5, dtype=bool), "3-point"
    original = object()
    attempted = []

    def fallback(*actual):
        assert all(got is expected for got, expected in zip(actual, args, strict=True))
        return original

    def failed(packed, size):
        attempted.append(packed[-size:].copy())
        raise RuntimeError("Unavailable kernel")

    dense, remember = _candidate_derivative(trial, _candidate_inputs(trial), failed, fallback, elca.transit)
    assert dense(*args) is original
    remember(trial.time.copy(), trial.prior)
    assert dense(*args) is original
    result = remember(trial.time, trial.prior)
    expected = result.tobytes()
    result *= 2
    x[-1] = -0.
    assert dense(*args) is original and not attempted
    x[-1] = 0.
    assert dense(*args) is original and dense(*args) is original
    assert len(attempted) == 1 and attempted[0].tobytes() == expected


def test_airmass_changes_reuse_the_model_without_mutating_saved_values():
    times, values = fixture()
    cached = ExactTransitModels(elca.transit)
    expected = elca.transit(times, values)
    actual = cached(times, values)
    actual *= 17
    values.update(a1=2., a2=.3)
    repeated = cached(times.copy(), values)
    assert repeated.tobytes() == expected.tobytes()
    repeated[0] = 999
    assert cached(times, values).tobytes() == expected.tobytes()
    assert (cached.hits, cached.misses) == (2, 1)


@pytest.mark.parametrize('parameter', PARAMETERS)
def test_every_transit_parameter_invalidates_the_model(parameter):
    times, values = fixture()
    cached = ExactTransitModels(elca.transit)
    cached(times, values)
    values[parameter] = np.nextafter(values[parameter], np.inf)
    assert cached(times, values).tobytes() == elca.transit(times, values).tobytes()
    assert cached.misses == 2


def test_changed_timestamps_and_signed_zero_never_alias():
    times, values = fixture()
    cached = ExactTransitModels(elca.transit)
    cached(times, values)
    times[0] = np.nextafter(times[0], np.inf)
    cached(times, values)
    values['ecc'] = -0.
    cached(times, values)
    assert cached.misses == 3


def test_other_input_types_use_original_dtype_and_promotion_rules():
    times, values = fixture()
    cached = ExactTransitModels(elca.transit)
    for array in (times.astype('float32'), times.view(np.recarray)):
        assert cached(array, values).tobytes() == elca.transit(array, values).tobytes()
    values['per'] = np.float32(3)
    assert cached(times, values).tobytes() == elca.transit(times, values).tobytes()
    assert not cached.cache


def test_warning_and_exception_behavior_is_retained():
    times, values = fixture()
    def warning(*args):
        warnings.warn('upstream warning', RuntimeWarning)
        return np.ones_like(times)
    cached = ExactTransitModels(warning)
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter('always')
        cached(times, values)
        cached(times, values)
    assert len(recorded) == 2
    assert not cached.cache
    showwarning = warnings.showwarning
    def failure(*args):
        raise ValueError('upstream failure')
    with pytest.raises(ValueError, match='upstream failure'):
        ExactTransitModels(failure)(times, values)
    assert warnings.showwarning is showwarning


def test_numerical_policy_changes_invalidate_previous_results():
    times, values = fixture()
    cached = ExactTransitModels(elca.transit)
    cached(times, values)
    with np.errstate(all='raise'):
        cached(times, values)
    with warnings.catch_warnings():
        warnings.simplefilter('always')
        cached(times, values)
    assert cached.misses == 3


def test_lru_and_byte_limits_bound_retained_models():
    times, values = fixture()
    for options in ({'max_entries': 2}, {'max_bytes': 2200}):
        cached = ExactTransitModels(elca.transit, **options)
        for change in range(20):
            values['rprs'] = .1 + change / 1000
            cached(times, values)
        assert len(cached.cache) == 2
        assert cached.bytes <= 2200


def test_complete_candidate_fit_is_byte_identical_and_context_restores_model():
    times, values = fixture()
    flux = elca.transit(times, values) + np.sin(np.arange(len(times))) * 2e-5
    arguments = times, flux, np.full(len(times), .0002), np.ones(len(times)), values, {
        'rprs': [.07, .13], 'tmid': [values['tmid']-.005, values['tmid']+.005],
        'inc': [85., 90.], 'a1': [.9, 1.1], 'a2': [-1., 1.]}
    original = elca.transit
    expected = elca.lc_fitter(*copy.deepcopy(arguments), mode='lm', verbose=False)
    with cached_transit_models() as cached:
        actual = elca.lc_fitter(*copy.deepcopy(arguments), mode='lm', verbose=False)
        assert cached.hits > cached.misses / 3
    assert elca.transit is original
    assert actual.parameters == expected.parameters
    assert actual.errors == expected.errors
    for name in ('transit', 'model', 'residuals', 'transit_upsample', 'detrended', 'detrendederr'):
        assert getattr(actual, name).tobytes() == getattr(expected, name).tobytes()
