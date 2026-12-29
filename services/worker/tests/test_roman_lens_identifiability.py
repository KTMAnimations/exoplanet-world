"""Controlled light curves for the fixed-geometry and gap diagnostics."""

import json
import unittest

import numpy as np

from app.roman.lens_fit import Data, summary
from app.roman.lens_identifiability import identify_geometry
from app.roman.lens_physics import fwhm_days, single_excess


def example(t, *, u0=0.4, te=0.08, rho=None, center=0, band=None, defect=False):
    t = np.asarray(t)
    if band is None:
        band = np.full(len(t), "F146")
    main = band == "F146"
    exp = np.where(main, 0.002, 0.003)
    excess = single_excess(t - center, exp, u0, te, rho)
    flux = np.where(main, 1.0, 3.0) + np.where(main, u0, u0 * 0.3) * excess
    weights = np.ones_like(flux)
    if defect:
        flux[2] += 1
        weights[2] = 0.001
    data = Data(
        origin=2461000.0 + t[0],
        t=t - t[0],
        f=flux,
        e=np.where(main, 0.012, 0.007),
        exp=exp,
        band=band,
        direct=True,
        index=np.arange(len(t)),
    )
    fit = summary(
        data,
        "PSPL" if rho is None else "FSPL",
        {
            "offset_days": center - t[0],
            "u0": u0,
            "t_e_days": te,
            "rho": rho,
            "fwhm_days": fwhm_days(te, u0, rho),
        },
        excess,
        k=3 + int(rho is not None),
        weights=weights if defect else None,
    )
    return data, fit


class LensIdentifiabilityTests(unittest.TestCase):
    def test_blended_event_cannot_distinguish_a_shorter_timescale(self):
        t = np.r_[np.linspace(-14, -13.94, 4), np.linspace(-0.1, 0.1, 35)]
        data, fit = example(t, u0=0.0001, te=450)
        result = identify_geometry(data, fit, "F146")
        self.assertTrue(result["factor_three_degenerate"])
        self.assertLess(result["factor_three_delta_chi2"], 1)
        self.assertEqual(result["gap_count"], 1)
        self.assertEqual(result["local_baseline_points"], 0)
        self.assertEqual(result["separated_baseline_points"], 4)
        self.assertEqual(result["local_points"], 35)
        trials = result["factor_three_trials"]
        self.assertTrue(trials["shorter"]["admissible"])
        self.assertEqual(trials["shorter"]["t_e_days"], 150)
        self.assertFalse(trials["longer"]["admissible"])
        self.assertEqual(trials["longer"]["outside_bounds"], ["t_e_days"])
        json.dumps(result, allow_nan=False)

    def test_finite_source_profiles_each_band_with_ordinary_weights(self):
        t = np.linspace(-0.28, 0.28, 121)
        band = np.where(np.arange(len(t)) % 2, "F087", "F146")
        data, fit = example(t, u0=0.2, te=0.05, rho=0.22, band=band, defect=True)
        result = identify_geometry(data, fit, "F146")
        self.assertFalse(result["factor_three_degenerate"])
        self.assertLess(result["nominal_chi2"], fit.model["chi2"])
        self.assertEqual(result["gap_count"], 0)
        for key, factor in (("shorter", 1 / 3), ("longer", 3)):
            with self.subTest(key=key):
                trial = result["factor_three_trials"][key]
                self.assertTrue(trial["admissible"])
                self.assertAlmostEqual(trial["rho"] * trial["t_e_days"], 0.22 * 0.05)
                self.assertAlmostEqual(trial["u0"] * trial["t_e_days"], 0.2 * 0.05)
                x = single_excess(
                    t, data.exp, 0.2 / factor, 0.05 * factor, 0.22 / factor
                )
                chi2 = 0.0
                for group in data.groups.values():
                    mat = (
                        np.column_stack([np.ones(len(group)), x[group]])
                        / data.e[group, None]
                    )
                    y = data.f[group] / data.e[group]
                    coeff = np.linalg.lstsq(mat, y, rcond=None)[0]
                    self.assertGreater(coeff[1], 0)
                    chi2 += np.sum((y - mat @ coeff) ** 2)
                self.assertAlmostEqual(trial["chi2"], chi2, places=6)
                self.assertAlmostEqual(
                    trial["delta_chi2"], chi2 - result["nominal_chi2"], places=6
                )

    def test_alternatives_outside_fit_bounds_are_excluded_without_clipping(self):
        t = np.linspace(-0.1, 0.1, 21)
        for u0, te, rho, smaller, larger in [
            (3, 200, None, "u0", "t_e_days"),
            (0.4, 0.003, 0.00002, "t_e_days", "rho"),
            (0.4, 200, 18, "rho", "t_e_days"),
            (0.00002, 0.003, None, "t_e_days", "u0"),
        ]:
            with self.subTest(u0=u0, te=te, rho=rho):
                data, fit = example(t, u0=u0, te=te, rho=rho)
                result = identify_geometry(data, fit, "F146")
                self.assertIsNone(result["factor_three_delta_chi2"])
                self.assertFalse(result["factor_three_degenerate"])
                for key, name in (("shorter", smaller), ("longer", larger)):
                    trial = result["factor_three_trials"][key]
                    self.assertFalse(trial["admissible"])
                    self.assertIsNone(trial["chi2"])
                    self.assertIsNone(trial["delta_chi2"])
                    self.assertEqual(trial["outside_bounds"], [name])

    def test_secondary_band_cannot_bridge_a_gap_in_the_primary_band(self):
        t = np.linspace(0, 1, 101)
        band = np.where((t > 0.2) & (t < 0.8), "F087", "F146")
        for center, local, inside, outside in [
            (0.5, 0, True, False),
            (1.1, 21, False, True),
            (-0.1, 21, False, True),
            (0.9, 21, False, False),
        ]:
            with self.subTest(center=center):
                data, fit = example(t, te=0.02, center=center, band=band)
                check = identify_geometry(data, fit, "F146")
                self.assertEqual(check["peak_in_gap"], inside)
                self.assertEqual(check["peak_outside_observations"], outside)
                self.assertEqual(check["local_points"], local)
                expected = (band == "F146") & (
                    np.abs(t - center) > 2 * fit.model["fwhm_days"]
                )
                self.assertEqual(
                    check["local_baseline_points"] + check["separated_baseline_points"],
                    expected.sum(),
                )
                if inside:
                    self.assertEqual(check["local_baseline_points"], 0)
