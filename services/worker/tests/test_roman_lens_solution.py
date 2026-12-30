"""Checks for evidence against adopting a local companion mass ratio."""

import json
import math
import unittest
from unittest.mock import patch

import numpy as np

from app.roman.assessment import assess
from app.roman.lens_fit import Data
from app.roman.lens_solution import _strongest, check_solution
from app.roman.report_text import _binary_checks


def data(t, band=None):
    t = np.asarray(t, float)
    n = len(t)
    return Data(
        2461821.0,
        t,
        np.ones(n),
        np.ones(n),
        np.zeros(n),
        np.array(band) if band is not None else np.full(n, "F146"),
        True,
        np.arange(n),
    )


def proposed(z, improvement=60.0, **edits):
    chi = float(z @ z)
    dof = len(z) - 9
    best = dict(
        q=1e-3,
        chi2=chi,
        reduced_chi2=chi / dof if dof > 0 else None,
        dof=dof,
        converged=True,
        at_bound=False,
        delta_bic=improvement,
        delta_bic_vs_parallax=55,
        delta_bic_vs_two_source=51,
    )
    best.update(edits)
    return {"best": best, "competing_geometries": 0}


class BinaryEvidenceTests(unittest.TestCase):
    def test_opposite_signs_and_independent_bands(self):
        d = data(np.repeat(np.arange(100), 2), ["A", "B"] * 100)
        z = np.zeros(200)
        z[40:80:2] = -2.5
        z[41:81:2] = 1.5
        block = _strongest(d, z)
        self.assertEqual(block["band"], "A")
        self.assertEqual(block["points"], 20)
        self.assertAlmostEqual(block["score"], -2.5 * math.sqrt(20))
        self.assertAlmostEqual(block["start"], d.origin + 20)
        self.assertAlmostEqual(block["end"], d.origin + 39)

    def test_gap_splits_a_coherent_run(self):
        d = data(np.r_[np.arange(10), 100 + np.arange(10)])
        z = np.full(20, 2.0)
        block = _strongest(d, z)
        self.assertEqual(block["points"], 5)
        self.assertLess(block["end"], d.origin + 10)
        self.assertAlmostEqual(block["score"], math.sqrt(5) * 2)

    def check(self, z=None, *, ref=None, trial=None, counter=0, **edits):
        if z is None:
            z = np.zeros(150)
        d = data(np.arange(len(z)) / 100)
        b = proposed(z, **edits)
        b["competing_geometries"] = counter
        if ref is None:
            ref = np.sqrt(z**2 + 1.0)

        def run(d, best, q):
            if q == best["q"]:
                return z
            return np.ones(len(z)) * 3 if trial is None else trial(q)

        with patch("app.roman.lens_solution._residual", side_effect=run):
            out = check_solution(d, b, ref)
        return json.loads(json.dumps(out, allow_nan=False))

    def test_local_qualification_is_only_a_consistency_check(self):
        out = self.check()
        self.assertEqual(out["status"], "local_fit")
        self.assertFalse(out["issues"])
        self.assertEqual(out["trials"]["half"]["q"], 0.0005)
        self.assertEqual(out["trials"]["double"]["q"], 0.002)
        self.assertEqual(out["strongest_point"]["remaining_delta_bic"], 59)

    def test_weak_models_and_missing_parallax(self):
        for name, key in (
            ("single", "improvement"),
            ("parallax", "delta_bic_vs_parallax"),
            ("two_source", "delta_bic_vs_two_source"),
        ):
            with self.subTest(key=key):
                out = self.check(**{key: 10})
                self.assertEqual(out["issues"], [name])
                self.assertEqual(out["status"], "unconstrained")
        out = self.check(delta_bic_vs_parallax=None)
        self.assertEqual(out["issues"], ["parallax"])
        self.assertEqual(self.check(at_bound=True)["issues"], ["optimizer"])
        self.assertEqual(self.check(converged=False)["issues"], ["optimizer"])
        self.assertEqual(self.check(counter=1)["issues"], ["competitive"])

    def test_weak_point_and_cluster_below_global_scatter_limit(self):
        z = np.zeros(1000)
        z[200:205] = 4.0
        ref = np.sqrt(z**2 + 0.1)
        ref[75] = 10
        out = self.check(z, ref=ref)
        self.assertEqual(out["issues"], ["structure", "leverage"])
        self.assertEqual(out["largest_residual"]["points"], 5)
        self.assertAlmostEqual(out["strongest_point"]["epoch"], 2461821.75)
        self.assertEqual(out["strongest_point"]["remaining_delta_bic"], -40)

    def test_poor_global_fit_without_a_large_window(self):
        out = self.check(np.tile([2.0, -2.0], 200))
        self.assertEqual(out["issues"], ["fit"])
        self.assertEqual(self.check(np.zeros(9))["issues"], ["fit"])

    def test_restricted_trial_can_disqualify_but_never_change_geometry(self):
        out = self.check(q=0.9, trial=lambda q: np.r_[1.0, np.zeros(149)])
        self.assertEqual(out["issues"], ["ratio"])
        self.assertEqual(out["trials"]["half"]["delta_chi2"], 1)
        self.assertEqual(out["trials"]["double"]["status"], "outside_bounds")
        self.assertIsNone(out["trials"]["double"]["delta_chi2"])
        out = self.check(q=1e-7, trial=lambda q: np.zeros(150))
        self.assertEqual(out["trials"]["half"]["status"], "outside_bounds")
        self.assertEqual(out["issues"], ["ratio"])

    def test_failed_trial_and_failed_replay_are_explicit(self):
        def broken(q):
            raise ArithmeticError()

        out = self.check(trial=broken)
        self.assertEqual(out["status"], "unconstrained")
        self.assertEqual(out["issues"], ["incomplete"])
        self.assertEqual(out["trials"]["double"]["status"], "unavailable")
        self.assertEqual(self.check(chi2=8)["issues"], ["incomplete"])

    def test_no_diagnostic_on_screen_or_old_results(self):
        self.assertEqual(_binary_checks({"status": "not_run"}), [])
        b = proposed(np.zeros(45))
        report = "\n".join(_binary_checks(b))
        self.assertIn("Refit to check", report)
        self.assertNotIn("Remaining ΔBIC", report)

    def test_weak_ratio_keeps_a_time_sensitive_anomaly_for_review(self):
        b = proposed(np.zeros(150))
        check = self.check(delta_bic_vs_parallax=None)
        b["mass_ratio_check"] = check
        signal = {
            "kind": "microlensing",
            "vetting": {"status": "candidate"},
            "anomalies": [{"near_event": True}],
            "binary_lens": b,
        }
        review = assess(signal)
        self.assertEqual(review["disposition"], "anomaly")
        self.assertIn("Binary mass ratio", review["applied_checks"])
        self.assertIn("mass ratio", " ".join(review["reasons"]))
        report = "\n".join(_binary_checks(b))
        self.assertIn("trial value", report)
        self.assertIn("0.0005", report)
        self.assertIn("parallax", report)
        self.assertIn("Remaining ΔBIC", report)
        self.assertIn("2461821.00000000", report)

    def test_unflagged_mass_ratio_is_still_local(self):
        b = proposed(np.zeros(150))
        b["mass_ratio_check"] = self.check()
        report = "\n".join(_binary_checks(b))
        self.assertIn("Local solution only", report)
        self.assertIn("not a confidence interval", report)
