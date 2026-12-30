"""Targeted physical-model checks, including degeneracy and exact replay."""

from dataclasses import replace
import json
import math
import unittest

import numpy as np
from astropy import units as u
from astropy.coordinates import get_body_barycentric_posvel
from astropy.time import Time
from VBMicrolensing import VBMicrolensing

from app.roman.lens_fit import fit_point, prepare
from app.roman.lens_parallax import fit_parallax
from app.roman.lensing import LensConfig, fit_lens, lensing_series, model_flux
from app.roman.models import LightCurve, Source


class RomanLensFollowupTests(unittest.TestCase):
    def test_blind_close_and_wide_binary_lenses(self):
        # Midpoint injections use the documented native convention directly.
        # Only the light curve goes to search. No true parameters are given.
        t = np.linspace(-4, 4, 401)
        solver = VBMicrolensing()
        solver.RelTol = solver.Tol = 2e-5
        cfg = LensConfig(
            binary_grid_points=72, binary_max_nfev=25, binary_refine_points=0
        )
        for s, q, u0, alpha, sign in [
            (0.8, 0.0002, 0.22, 3.652, "negative"),
            (1.25, 0.0005, 0.2, 0.3526, "positive"),
        ]:
            with self.subTest(s=s):
                p = [
                    math.log(s),
                    math.log(q),
                    u0,
                    alpha,
                    math.log(0.002),
                    math.log(2),
                    0.0,
                ]
                mag = np.asarray(solver.BinaryLightCurve(p, t.tolist())[0])
                c = LightCurve(
                    Source("synthetic"),
                    2461700.5 + t,
                    500 + 500 * mag + np.random.default_rng(321).normal(0, 1.7, len(t)),
                    np.full(len(t), 1.7),
                    np.repeat("F146", len(t)),
                    np.full(len(t), 52.0),
                    np.zeros(len(t)),
                    "BJD_TDB",
                )
                signal = json.loads(
                    json.dumps(fit_lens(c, config=cfg), allow_nan=False)
                )["signals"][0]
                self.assertEqual(signal["anomalies"][0]["sign"], sign)
                binary = signal["binary_lens"]
                self.assertEqual(binary["status"], "fitted")
                self.assertFalse(binary["global_minimum_established"])
                self.assertEqual(binary["comparison_points"], len(t))
                self.assertLess(binary["optimization_points"], len(t))
                best = binary["best"]
                self.assertAlmostEqual(best["s"], s, delta=0.025)
                self.assertAlmostEqual(best["q"] / q, 1, delta=0.25)
                self.assertGreater(best["delta_bic"], 100)
                self.assertGreater(best["delta_bic_vs_two_source"], 100)
                self.assertTrue(binary["alternatives"])
                ratio = binary["mass_ratio_check"]
                self.assertEqual(ratio["status"], "unconstrained")
                # The light curve contains no observer positions.
                self.assertIn("parallax", ratio["issues"])
                self.assertNotIn("incomplete", ratio["issues"])
                self.assertEqual(ratio["largest_residual"]["band"], "F146")
                self.assertIn("remaining_delta_bic", ratio["strongest_point"])
                self.assertTrue(any("trial value" in f for f in signal["flags"]))
                for trial in ratio["trials"].values():
                    self.assertEqual(trial["status"], "evaluated")
                data = lensing_series(c, signal)
                chi2 = np.sum(((data["flux"] - data["binary"]) / data["error"]) ** 2)
                self.assertAlmostEqual(chi2, best["chi2"], delta=0.05)

    def test_parallax_sign_degeneracy_and_ephemeris_replay(self):
        # At (RA, Dec) = (0, 0), north and east are the z and y axes.
        t0 = 2461550.0
        t = t0 + np.linspace(-120, 120, 300)
        pos, vel = get_body_barycentric_posvel(
            "earth", Time(t0, format="jd", scale="tdb")
        )
        orbit, _ = get_body_barycentric_posvel(
            "earth", Time(t, format="jd", scale="tdb")
        )
        observer = orbit.xyz.T.to_value(u.au) * 1.01
        tangent = pos.xyz.to_value(u.au) + (t - t0)[:, None] * vel.xyz.to_value(
            u.au / u.day
        )
        displacement = tangent - observer
        dn, de = displacement[:, 2], displacement[:, 1]
        pn, pe = 0.25, -0.17
        tau = (t - t0) / 37 + pn * dn + pe * de
        beta = 0.28 + pn * de - pe * dn
        x = tau**2 + beta**2
        mag = (x + 2) / np.sqrt(x * (x + 4))
        extras = {
            f"observer_{name}_km": observer[:, i] * u.au.to(u.km)
            for i, name in enumerate("xyz")
        }
        c = LightCurve(
            Source("synthetic", ra_deg=0.0, dec_deg=0.0),
            t,
            300 + 700 * mag + np.random.default_rng(555).normal(0, 0.3, len(t)),
            np.full(len(t), 0.3),
            np.repeat("F146", len(t)),
            np.full(len(t), 50.0),
            np.zeros(len(t)),
            "BJD_TDB",
            extras=extras,
        )
        data, _ = prepare(c)
        fit = fit_point(data, t0 - data.origin, 26)
        m = fit_parallax(c, data, fit)
        self.assertEqual(m["status"], "fitted")
        self.assertGreater(m["delta_bic"], 100)
        self.assertLess(m["opposite_sign"]["u0"] * m["u0"], 0)
        branch = m if m["u0"] > 0 else m["opposite_sign"]
        self.assertAlmostEqual(branch["pi_e_north"], pn, delta=0.04)
        self.assertAlmostEqual(branch["pi_e_east"], pe, delta=0.04)
        signal = {"alternatives": {"parallax": m}}
        replay = model_flux(
            signal,
            t,
            c.band,
            c.exposure_s,
            model="parallax",
            observer_km=observer * u.au.to(u.km),
        )
        self.assertAlmostEqual(
            np.sum(((c.flux - replay) / data.e) ** 2), m["chi2"], delta=0.002
        )
        with self.assertRaises(ValueError):
            model_flux(signal, t, c.band, model="parallax")
        for bad in (
            replace(c, extras={}),
            replace(c, time_system="JD_UTC"),
            replace(c, extras={k: np.zeros(len(t)) for k in extras}),
        ):
            self.assertEqual(fit_parallax(bad, data, fit)["status"], "unavailable")
