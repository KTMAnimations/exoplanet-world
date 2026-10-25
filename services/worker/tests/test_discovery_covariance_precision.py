"""Optional research dependency tests: independent covariance algebra, not app policy."""

import sys
from pathlib import Path

import numpy as np
import unittest

try:
    import celerite2 as celerite
    from celerite2 import terms
except ImportError:
    celerite = None

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from discovery_covariance import precision  # noqa: E402


def fixture(n=257, rotation=True):
    rng = np.random.default_rng(28762 + n)
    t = np.cumsum(rng.uniform(0.002, 0.015, n))
    t[n // 2 :] += 1.5
    error = rng.uniform(0.0001, 0.001, n)
    y = rng.normal(0, 0.002, n)
    kernel = (
        terms.RotationTerm(sigma=0.01, period=1.9, Q0=2.0, dQ=1.5, f=0.5)
        if rotation
        else terms.SHOTerm(sigma=0.01, rho=0.15, Q=1.7)
    ) + terms.RealTerm(a=0.002**2, c=0.3)
    gp = celerite.GaussianProcess(kernel)
    gp.compute(t, yerr=error)
    return rng, t, y, error, kernel, gp


def dense_comparisons(n, rotation):
    rng, t, y, error, kernel, gp = fixture(n, rotation)
    engine = precision.SemiseparableGLS(gp, y, t)
    inverse = np.linalg.inv(kernel.to_dense(t, error**2))
    a1 = inverse @ np.ones(n)
    projected = inverse - np.outer(a1, a1) / a1.sum()
    for _ in range(45):
        edges = np.sort(rng.choice(np.arange(n + 1), 6, replace=False))
        lo, hi = edges[::2], edges[1::2]
        template = np.zeros(n)
        for a, b in zip(lo, hi):
            template[a:b] = 1
        expected = [-template @ projected @ y, template @ projected @ template]
        score = engine.union(lo, hi)
        np.testing.assert_allclose(
            [score["numerator"], score["denominator"]], expected, rtol=2e-8, atol=2e-5
        )
        for a, b in zip(lo, hi):
            template[:] = 0
            template[a:b] = 1
            num, den = engine.events([a], [b])
            np.testing.assert_allclose(
                [num[0], den[0]],
                [-template @ projected @ y, template @ projected @ template],
                rtol=2e-8,
                atol=2e-5,
            )


def nuisance_comparisons():
    _, t, y, _, _, gp = fixture()
    original = precision.SemiseparableGLS(gp, y, t)
    shifted = precision.SemiseparableGLS(gp, y + 0.01, t)
    lo, hi = np.array([10, 30, 50]), np.array([30, 50, 70])
    a, b = original.union(lo, hi), shifted.union(lo, hi)
    np.testing.assert_allclose(
        [a["numerator"], a["denominator"]],
        [b["numerator"], b["denominator"]],
        rtol=2e-9,
        atol=1e-6,
    )
    independent = original.events(lo, hi)[1].sum()
    assert not np.isclose(independent, a["denominator"], rtol=1e-3)
    constant = original.union([0], [len(y)])
    np.testing.assert_allclose(
        [constant["numerator"], constant["denominator"]], [0, 0], atol=2e-5
    )


def batch_comparisons(test):
    _, t, y, _, _, gp = fixture()
    engine = precision.SemiseparableGLS(gp, y, t)
    items = [([1, 70], [9, 80]), ([], []), ([24], [24])]
    scores = engine.unions(items)
    for score, (lo, hi) in zip(scores, items):
        expected = precision.direct(gp, y, lo, hi)
        np.testing.assert_allclose(
            [score["numerator"], score["denominator"]], expected, rtol=2e-9, atol=1e-5
        )
    assert engine.unions([]) == []
    for lo, hi in [([-1], [2]), ([0], [len(y) + 1]), ([5], [4]), ([1, 3], [5, 8])]:
        with test.assertRaises(ValueError):
            engine.union(lo, hi)
    with test.assertRaisesRegex(ValueError, "memory budget"):
        precision.SemiseparableGLS(gp, y, t, max_tree_bytes=1)
    with test.assertRaisesRegex(ValueError, "factorization"):
        precision.SemiseparableGLS(gp, y, t + 0.00001)


@unittest.skipIf(
    celerite is None, "Optional offline celerite2==0.3.2 research dependency"
)
class CovariancePrecisionTests(unittest.TestCase):
    def test_dense_inverse_for_multiple_kernels_sizes_and_irregular_cadences(self):
        for n in (37, 257, 521):
            for rotation in (False, True):
                with self.subTest(n=n, rotation=rotation):
                    dense_comparisons(n, rotation)

    def test_constant_nuisance_and_cross_event_correlations(self):
        nuisance_comparisons()

    def test_batching_empty_events_and_failures(self):
        batch_comparisons(self)


if __name__ == "__main__":
    unittest.main()
