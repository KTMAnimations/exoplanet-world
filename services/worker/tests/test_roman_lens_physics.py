"""Reference calculations independent of the detection statistic and optimizer."""

import math
import unittest

import numpy as np
from scipy.integrate import quad

from app.roman.lensing import (
    binary_magnification,
    finite_magnification,
    point_magnification,
)
from app.roman.lens_physics import fwhm_days, point_excess, single_excess


def magnification(u):
    return (u * u + 2) / (u * math.sqrt(u * u + 4))


class LensPhysicsTests(unittest.TestCase):
    def test_point_lens_and_far_wings(self):
        self.assertTrue(math.isinf(point_magnification(0.0)))
        self.assertAlmostEqual(point_magnification(1), 3 / math.sqrt(5), places=13)
        self.assertAlmostEqual(point_excess(1e5) * 1e20, 2, places=8)
        u = np.array([0.001, 0.01, 0.4, 1.3, 2.0, 10.0])
        np.testing.assert_allclose(
            point_magnification(-u), [magnification(v) for v in u]
        )

    def test_uniform_disk_center_and_limb(self):
        for rho in [1e-4, 0.01, 0.1, 1.0, 3.0, 10.0]:
            with self.subTest(rho=rho):
                center = math.sqrt(rho * rho + 4) / rho
                limb = (2 * rho + 2 * (1 + rho**2) * math.atan(rho)) / (
                    math.pi * rho**2
                )
                mag = finite_magnification(np.array([0, rho]), rho)
                np.testing.assert_allclose(mag, [center, limb], rtol=1e-10)
                near = finite_magnification(rho * np.array([1 - 1e-9, 1 + 1e-9]), rho)
                np.testing.assert_allclose(near, limb, rtol=2e-7)
        with self.assertRaises(ValueError):
            finite_magnification(1, 0)

    def test_disk_against_independent_area_integral(self):
        # Source-centered numerical surface integral, exterior lens.
        for u, rho in [(0.100, 0.01), (0.55, 0.5), (2.0, 0.009)]:

            def shell(x):
                def integrand(phi):
                    return magnification(
                        math.hypot(u + rho * x * math.cos(phi), rho * x * math.sin(phi))
                    )

                return 2 * x * quad(integrand, 0, math.pi, epsabs=1e-10)[0] / math.pi

            expected = quad(shell, 0, 1, epsabs=1e-9)[0]
            self.assertAlmostEqual(finite_magnification(u, rho) / expected, 1, places=8)

    def test_fwhm_is_half_the_excess(self):
        for rho in (None, 0.6, 1.5):
            for u0 in (0.01, 0.15, 1.2):
                te = 5.4
                dt = fwhm_days(te, u0, rho) / 2
                peak = single_excess(0.0, 0.0, u0, te, rho)
                half = single_excess(dt, 0.0, u0, te, rho)
                self.assertAlmostEqual(half / peak, 0.5, places=8)

    def test_exposure_integration_resolves_narrow_cusp(self):
        dt = np.array([-0.01, 0.0, 0.0001, 0.01])
        exp = 0.0008
        u0, te = 0.00025, 0.08
        expected = np.array(
            [
                quad(
                    lambda t: magnification(math.hypot(u0, t / te)) - 1,
                    d - exp / 2,
                    d + exp / 2,
                    points=[0],
                )[0]
                / exp
                for d in dt
            ]
        )
        measured = single_excess(dt, exp, u0, te)
        np.testing.assert_allclose(measured, expected, rtol=1e-6)
        self.assertLess(measured[1], 0.3 * point_excess(u0))

    def test_binary_published_vbmicrolensing_example_and_trajectory(self):
        # BinaryLenses.md gives 18.28 at X=Y=0.01, s=0.8, q=0.1, rho=0.01.
        params = dict(
            epoch=0.0, u0=0.01, alpha_rad=math.pi, s=0.8, q=0.1, t_e_days=1.0, rho=0.01
        )
        mag = binary_magnification(0.01, **params)
        self.assertAlmostEqual(mag, 18.28, delta=0.005)
        reflected = binary_magnification(0.01, **{**params, "u0": -0.01})
        self.assertAlmostEqual(mag, reflected, places=6)
        # Time translation and finite-exposure integration must be reproducible.
        translated = binary_magnification(2461234.51, **{**params, "epoch": 2461234.5})
        self.assertAlmostEqual(mag, translated, places=5)
        t = np.array([0.009, 0.010, 0.011])
        fast = binary_magnification(t, exposure_s=60.0, **params)
        slow = binary_magnification(t, exposure_s=60.0, nodes=15, **params)
        np.testing.assert_allclose(fast, slow, rtol=5e-5)

    def test_reject_invalid_native_parameters(self):
        params = dict(
            epoch=0.0, u0=0.1, alpha_rad=0.1, s=0.8, q=0.1, t_e_days=1.0, rho=0.01
        )
        for key, value in (
            ("s", 0),
            ("q", -1),
            ("q", 2),
            ("rho", 0),
            ("epoch", np.nan),
        ):
            with self.assertRaises(ValueError):
                binary_magnification(np.arange(3), **{**params, key: value})
