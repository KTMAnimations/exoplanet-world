from unittest.mock import Mock, patch

import numpy as np
from scipy.optimize import _numdiff

from app.exotic_claret import _bounded_steps, bounded_derivative


def test_bound_steps_match_scipy_at_both_edges():
    step = float(_numdiff._eps_for_method(np.dtype(float), np.dtype(float), "3-point"))
    rng = np.random.default_rng(271)
    for n in (5, 7):
        for _ in range(150):
            x = rng.uniform(-1.e5, 1.e5, n)
            x[:3] = -0., 0., 2460128.345
            f = np.ones(20)
            h = _numdiff._compute_absolute_step(None, x, f, "3-point")
            distances = rng.choice([0., .25, .499, .501, 1., 2., 22.], size=(2, n)) * np.abs(h)
            distances[0, np.sum(distances, axis=0) == 0] = 1.
            lower, upper = x - distances[0], x + distances[1]
            standard = _numdiff._adjust_scheme_to_bounds(x, h, 1, "2-sided", lower, upper)
            for bounds in ((lower, upper), [lower.tolist(), upper.tolist()]):
                result = _bounded_steps(x, bounds, step)
                for a, b in zip(result, standard, strict=True):
                    assert a.dtype == b.dtype and a.tobytes() == b.tobytes()


def test_unknown_or_unsupported_inputs_defer_to_scipy():
    x = np.zeros(5)
    for bounds in [None, (0., 1.), [np.zeros(5)], [np.zeros(5), np.ones(4)],
                   [np.zeros(5), np.full(5, np.inf)], [np.zeros(5), np.full(5, np.nan)],
                   [np.ones(5), np.zeros(5)], [np.zeros(5), np.zeros(5)]]:
        assert _bounded_steps(x, bounds, 1.e-5) is None
    for bad in (np.nan, np.inf, -np.inf):
        x[1] = bad
        assert _bounded_steps(x, (np.zeros(5), np.ones(5)), 1.e-5) is None
    for version in ("1.12.1", "2.0.0"):
        with patch("scipy.__version__", version):
            assert bounded_derivative(_numdiff.approx_derivative, Mock()) is _numdiff.approx_derivative
