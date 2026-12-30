from unittest.mock import Mock

import numpy as np
import pytest
from scipy.optimize._lsq.common import solve_lsq_trust_region
from scipy.optimize._lsq.trf import select_step, trf

from app.exotic_trust import _matches, _same_selection, accelerated_trf, checked_selection, checked_step


def inputs(n):
    return n, 77, np.arange(n, dtype=float), np.linspace(5., 1., n), np.eye(n), 1., 0.


def test_native_solver_and_unsupported_inputs_are_unchanged():
    assert accelerated_trf(trf) is trf
    kernel = Mock(side_effect=solve_lsq_trust_region)
    step = checked_step(solve_lsq_trust_region, kernel)
    kernel.reset_mock()
    for n in (4, 6, 8):
        args = inputs(n)
        assert _matches(step(*args), solve_lsq_trust_region(*args))
    args = inputs(5)
    assert _matches(step(*args, rtol=.002), solve_lsq_trust_region(*args, rtol=.002))
    with np.errstate(under="raise"):
        assert _matches(step(*args), solve_lsq_trust_region(*args))
    kernel.assert_not_called()


@pytest.mark.parametrize("failure", ["wrong", "stopped", "unsupported"])
def test_first_actual_step_rechecks_and_recovers(failure):
    kernel = Mock(side_effect=solve_lsq_trust_region)
    step = checked_step(solve_lsq_trust_region, kernel)
    kernel.reset_mock()
    if failure == "wrong":
        kernel.side_effect = lambda *args: (np.zeros(5), 0., 0)
    elif failure == "stopped":
        kernel.side_effect = RuntimeError("kernel unavailable")
    else:
        kernel.side_effect = lambda *args: None
    for n in (5, 7, 5):
        args = inputs(n)
        assert _matches(step(*args), solve_lsq_trust_region(*args))
    assert kernel.call_count == (3 if failure == "unsupported" else 1)


def selection(n=5):
    x = np.zeros(n)
    return (x, np.eye(n), np.ones(n), np.arange(n, dtype=float), np.full(n, .2), np.full(n, .2),
            np.ones(n), 1., np.full(n, -1.), np.full(n, .1), .995)


@pytest.mark.parametrize("failure", ["wrong", "stopped", "unsupported", "malformed"])
def test_reflection_mismatch_never_changes_scipy_inputs(failure):
    kernel = Mock(return_value=None)
    if failure == "wrong":
        kernel.return_value = 1, np.full(25, -7.)
    elif failure == "stopped":
        kernel.side_effect = MemoryError
    elif failure == "malformed":
        kernel.return_value = 1, np.empty(0)
    choose = checked_selection(select_step, kernel)
    for _ in range(2):
        actual, expected = selection(), selection()
        assert _same_selection(choose(*actual), select_step(*expected), actual[4:6], expected[4:6])
    assert kernel.call_count == (2 if failure == "unsupported" else 1)


def test_reflection_delegates_other_shapes_and_arithmetic_modes():
    kernel = Mock()
    choose = checked_selection(select_step, kernel)
    for n in (4, 6, 8):
        actual, expected = selection(n), selection(n)
        assert _same_selection(choose(*actual), select_step(*expected), actual[4:6], expected[4:6])
    with np.errstate(under="raise"):
        choose(*selection())
    args = list(selection())
    args[1] = np.asfortranarray(args[1])
    choose(*args)
    kernel.assert_not_called()
