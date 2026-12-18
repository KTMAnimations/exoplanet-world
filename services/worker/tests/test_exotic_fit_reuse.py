import contextlib
import copy
import io
import sys
import warnings
from unittest.mock import Mock, patch

import numpy as np
import pytest
from exotic.api.elca import lc_fitter, transit

import app.exotic_fit_rows as fit_rows
from app.exotic_candidates import candidate_fitter
from app.exotic_fit_reuse import ReusedFits
from app.exotic_fit_rows import capture_fit_rows
from app.exotic_fitting import guarded_fitting
from test_exotic_fitting import native_fit


N = 80
TIMES = 2459928.8 + np.linspace(-.07, .07, N)
PLANET = dict(rprs=.05, aRs=6., pPer=2.15, inc=88., ecc=0., omega=90.,
              midT=2459928.8, midTUnc=.001, pPerUnc=.000001)
LD = [.4, .1, .1, 0.]
AIRMASS = np.linspace(1., 1.4, N)


def star(phase, depth=True):
    # A shallow transit with bounded scatter: the largest smoothed residual is
    # under two sigma, so whatever the bootstrap draws, the clip keeps every
    # row and equal measurements reach the fitter equal.
    shape = transit(TIMES, dict(rprs=.05, ars=6., per=2.15, inc=88., ecc=0., omega=90., tmid=2459928.8,
                                u0=.4, u1=.1, u2=.1, u3=0.)) if depth else 1.
    return 10000. * shape * (1 + .002 * np.sin(1.7 * np.arange(N) + phase))


def trials():
    target, other, comparison = star(0.), star(1.), star(2., depth=False)
    alone = np.ones(N)
    subset = np.r_[0:30, 34:N]
    first = (TIMES, target, comparison, AIRMASS, LD, PLANET, TIMES + .5), {}
    second = (TIMES, other, comparison, AIRMASS, LD, PLANET, TIMES + .5), {}
    third = (TIMES, target, alone, AIRMASS, LD, PLANET, TIMES + .5), {}
    fourth = ((TIMES[subset], target[subset], comparison[subset], AIRMASS[subset], LD, PLANET, TIMES[subset] + .5),
              {"_source_indices": subset})
    moved = first[0], {"_source_indices": np.arange(N) + 100}
    return [first, second, first, third, second, moved, third, fourth, first, fourth]


def identical(actual, expected):
    # Each search builds its own trial class, so compare those by name.
    assert (type(actual).__module__, type(actual).__qualname__) == (type(expected).__module__, type(expected).__qualname__)
    if isinstance(expected, np.ndarray):
        assert (actual.dtype, actual.shape, actual.tobytes()) == (expected.dtype, expected.shape, expected.tobytes())
    elif isinstance(expected, dict):
        assert list(actual) == list(expected)
        for name in expected:
            identical(actual[name], expected[name])
    elif isinstance(expected, (list, tuple)):
        assert len(actual) == len(expected)
        for pair in zip(actual, expected):
            identical(*pair)
    elif isinstance(expected, float):
        assert np.float64(actual).tobytes() == np.float64(expected).tobytes()
    elif hasattr(expected, "__dict__"):
        identical(vars(actual), vars(expected))
    else:
        assert actual == expected


def search(reuse):
    """The real candidate path, with the pinned clip, validation and row adapters."""
    namespace = native_fit().__globals__
    created = []

    def factory(trial):
        created.append(ReusedFits(trial) if reuse else trial)
        return created[-1]

    results = []
    state = np.random.get_state()
    try:
        np.random.seed(31)
        with patch.object(fit_rows, "ReusedFits", factory), guarded_fitting(namespace):
            for values, options in trials():
                fit, target, comparison = namespace["fit_lightcurve"](*values, **options)
                # EXOTIC deep-copies each new leader and retained reference star.
                results.append((fit, target, comparison, copy.deepcopy(fit)))
        following = np.random.bytes(4096)
    finally:
        np.random.set_state(state)
    return results, following, created[0]


def test_repeated_trials_reuse_fits_with_identical_bytes_rows_and_random_sequence():
    expected, expected_random, fitter = search(False)
    actual, actual_random, reused = search(True)
    assert not isinstance(fitter, ReusedFits)
    assert (reused.hits, reused.misses, reused.unkeyed) == (6, 4, 0)
    assert actual_random == expected_random
    for got, wanted in zip(actual, expected):
        identical(got, wanted)
        assert type(got[3]) is lc_fitter and "duration_expected" in vars(got[3])
    first, moved = actual[0][0], actual[5][0]
    assert first.transit.tobytes() == moved.transit.tobytes()
    np.testing.assert_array_equal(moved._source_rows, first._source_rows + 100)
    fits = [result[0] for result in actual]
    for index, fit in enumerate(fits):
        for other in fits[index + 1:]:
            assert fit.prior is not other.prior and fit.parameters is not other.parameters
            for name in ("time", "data", "dataerr", "airmass", "jd_times", "transit", "airmass_model", "model", "residuals"):
                assert not np.shares_memory(getattr(fit, name), getattr(other, name))


def test_equal_measurements_with_a_different_clip_are_fitted_again():
    namespace = native_fit().__globals__
    kept, dropped = np.zeros(N, bool), np.zeros(N, bool)
    dropped[7] = True
    namespace["sigma_clip"] = Mock(side_effect=[kept, dropped, kept, dropped])
    values = trials()[0][0]
    created = []
    with patch.object(fit_rows, "ReusedFits", lambda trial: created.append(ReusedFits(trial)) or created[0]):
        with guarded_fitting(namespace):
            fits = [namespace["fit_lightcurve"](*values)[0] for _ in range(4)]
    assert (created[0].hits, created[0].misses) == (2, 2)
    assert [len(fit.time) for fit in fits] == [N, N - 1, N, N - 1]
    assert fits[0].parameters != fits[1].parameters
    identical(vars(fits[2]), vars(fits[0]))
    identical(vars(fits[3]), vars(fits[1]))


def arguments():
    flux = star(0.) / 10000.
    prior = dict(rprs=.05, ars=6., per=2.15, inc=88., u0=.4, u1=.1, u2=.1, u3=0., ecc=0., omega=90.,
                 tmid=np.float64(2459928.8), a1=flux.mean(), a2=0)
    bounds = dict(rprs=[0, .0625], tmid=[2459928.775, 2459928.825], inc=[83., 90], a1=[.4, 2.1], a2=[-1, 1])
    return [TIMES.copy(), flux, np.full(N, .001), AIRMASS.copy(), prior, bounds]


def test_reused_fits_keep_the_callers_inputs_and_private_results():
    trial = candidate_fitter(lc_fitter)
    reused = ReusedFits(trial)
    expected = trial(*arguments(), jd_times=TIMES + .5, mode="lm")
    first = reused(*arguments(), jd_times=TIMES + .5, mode="lm")
    first.residuals[:] = 0
    first.parameters.clear()
    first.prior["rprs"] = 9.
    given = arguments()
    started = copy.deepcopy(given[4])
    julian = TIMES + .5
    second = reused(*given, jd_times=julian, mode="lm")
    assert (reused.hits, reused.misses) == (1, 1)
    assert type(second) is trial and list(vars(second)) == list(vars(expected))
    for name, value in zip(("time", "data", "dataerr", "airmass", "prior", "bounds"), given):
        assert getattr(second, name) is value
    assert second.jd_times is julian
    # The fit leaves its last evaluated parameters in the caller's dictionary.
    assert given[4] != started
    identical(vars(second), vars(expected))
    identical(vars(copy.deepcopy(second)), vars(copy.deepcopy(expected)))
    second.model += 1
    identical(vars(reused(*arguments(), jd_times=TIMES + .5, mode="lm")), vars(expected))


class Fitted:
    calls = 0

    def __init__(self, time, data, dataerr, airmass, prior, bounds, jd_times=None, mode="lm", verbose=True):
        type(self).calls += 1
        self.time, self.data, self.dataerr, self.airmass = time, data, dataerr, airmass
        self.prior, self.bounds, self.jd_times, self.mode = prior, bounds, jd_times, mode
        prior["a1"] = np.float64(data.mean())
        self.parameters = dict(prior)
        self.residuals = data - prior["a1"]


def key(reused, values=None, **changes):
    values = values or arguments()
    options = dict(jd_times=TIMES + .5, mode="lm")
    options.update(changes)
    return reused.key(*values, **options)


def test_every_bit_of_every_input_and_numerical_policy_is_in_the_key():
    reused = ReusedFits(Fitted)
    keys = [key(reused)]
    assert key(reused, copy.deepcopy(arguments())) == keys[0]
    for index in range(4):
        values = arguments()
        values[index][3] = np.nextafter(values[index][3], np.inf)
        keys.append(key(reused, values))
    keys += [key(reused, jd_times=TIMES + .25), key(reused, jd_times=None)]
    for name, value in arguments()[4].items():
        values = arguments()
        values[4][name] = value + 1 if type(value) is int else type(value)(np.nextafter(value, np.inf))
        keys.append(key(reused, values))
    for name, value in dict(rprs=np.float64(.05), tmid=2459928.8, a2=0., ecc=-0.).items():
        values = arguments()
        values[4][name] = value
        keys.append(key(reused, values))
    values = arguments()
    values[4] = dict(reversed(values[4].items()))
    keys.append(key(reused, values))
    for name in arguments()[5]:
        for side in range(2):
            values = arguments()
            values[5][name][side] = np.nextafter(float(values[5][name][side]), np.inf)
            keys.append(key(reused, values))
    values = arguments()
    values[5]["inc"] = tuple(values[5]["inc"])
    keys.append(key(reused, values))
    with np.errstate(over="raise"):
        keys.append(key(reused))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        keys.append(key(reused))
    assert None not in keys and len(set(keys)) == len(keys)


def test_unrecognised_calls_run_upstream_and_are_never_saved():
    reused = ReusedFits(Fitted)
    variants = []
    for index, change in [(0, lambda v: v.astype("float32")), (1, lambda v: np.repeat(v, 2)[::2]),
                          (2, lambda v: v.view(np.recarray)), (3, lambda v: v.reshape(1, -1)),
                          (4, lambda v: dict(v, per="2.15")), (4, lambda v: dict(v, a2=False)),
                          (5, lambda v: dict(v, a2=np.array([-1., 1.])))]:
        values = arguments()
        values[index] = change(values[index])
        variants.append((values, {}))
    shared = arguments()
    variants += [(arguments(), dict(mode="ns")), (arguments(), dict(verbose=False)), (shared, dict(jd_times=shared[0]))]
    for values, changes in variants:
        assert key(reused, values, **changes) is None
    assert reused.key(*arguments(), 200, jd_times=None, mode="lm") is None
    with np.errstate(divide="print"):
        assert key(reused) is None
    Fitted.calls = 0
    for _ in range(2):
        fit = reused(*arguments(), jd_times=TIMES + .5, mode="lm", verbose=False)
        assert fit.mode == "lm"
    assert (Fitted.calls, reused.unkeyed, reused.hits, len(reused.cache)) == (2, 2, 0, 0)


def test_fits_that_print_warn_or_fail_are_never_saved():
    class Printed(Fitted):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            print("removing bounds and trying again...")

    class Warned(Fitted):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            warnings.warn("overflow encountered in exp", RuntimeWarning)

    class Failed(Fitted):
        def __init__(self, *args, **kwargs):
            raise np.linalg.LinAlgError("singular candidate")

    stream, show = sys.stdout, warnings.showwarning
    output = io.StringIO()
    printed = ReusedFits(Printed)
    with contextlib.redirect_stdout(output):
        for _ in range(2):
            printed(*arguments(), jd_times=None, mode="lm")
            assert sys.stdout is output
    assert output.getvalue().count("removing bounds") == 2
    warned = ReusedFits(Warned)
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        for _ in range(2):
            warned(*arguments(), jd_times=None, mode="lm")
    assert len(recorded) == 2
    failed = ReusedFits(Failed)
    for _ in range(2):
        with pytest.raises(np.linalg.LinAlgError, match="singular candidate"):
            failed(*arguments(), jd_times=None, mode="lm")
    for reused in (printed, warned, failed):
        assert (reused.hits, reused.misses, len(reused.cache)) == (0, 2, 0)
    assert sys.stdout is stream and warnings.showwarning is show


def test_entry_and_byte_limits_bound_saved_fits():
    def fit(reused, change):
        values = arguments()
        values[1][0] += change
        return reused(*values, jd_times=TIMES + .5, mode="lm")

    for options, entries in (dict(max_entries=2), 2), (dict(max_bytes=13000), 2), (dict(max_bytes=5000), 0):
        reused = ReusedFits(Fitted, **options)
        for change in range(20):
            fit(reused, change)
        assert len(reused.cache) == entries
        assert reused.bytes == sum(size for _, _, size in reused.cache.values()) <= reused.max_bytes
        fit(reused, 19)  # The newest fit is still held, when any fits at all.
        fit(reused, 0)  # The oldest was dropped and is fitted again.
        assert (reused.hits, reused.misses) == (min(entries, 1), 22 - min(entries, 1))


def test_other_fitters_are_not_wrapped():
    original = native_fit()
    fitter = original.__globals__["lc_fitter"] = Mock()
    candidate = capture_fit_rows(original, optimize=True)
    assert candidate.__globals__["lc_fitter"].__wrapped__ is fitter
    original.__globals__["lc_fitter"] = lc_fitter
    candidate = capture_fit_rows(original, optimize=True)
    assert isinstance(candidate.__globals__["lc_fitter"].__wrapped__, ReusedFits)
