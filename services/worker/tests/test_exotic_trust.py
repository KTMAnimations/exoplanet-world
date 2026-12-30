from unittest.mock import Mock

import numpy as np
import pytest
from scipy.optimize._lsq.common import solve_lsq_trust_region
from scipy.optimize._lsq.trf import trf

from app.exotic_trust import _matches, accelerated_trf, checked_step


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
