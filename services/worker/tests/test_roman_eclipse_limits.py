"""Independent finite-exposure fixtures for conditional eclipse sensitivity."""

from __future__ import annotations

import json
import math
import unittest
from dataclasses import replace
from statistics import NormalDist

import numpy as np

from app.roman.eclipse_limits import eclipse_limits
from app.roman.models import LightCurve, Source
from app.roman.transit import TransitConfig, search_transits

T0 = 2462000.0
EPOCH = T0 + 0.5
P = 2.0
D = 0.1
DEPTH = 0.008


def ephemeris(**overrides):
    return {
        "kind": "transit",
        "source_id": "source",
        "time_system": "BJD_TDB",
        "band": "F146",
        "epoch": EPOCH,
        "period_days": P,
        "duration_hours": 24 * D,
        "depth": DEPTH,
        "baseline_end": T0 + 16,
        "fits": {"trapezoid": {"ingress_fraction": 0.2}},
        **overrides,
    }


def observations(*, secondary=0.0, odd=DEPTH, days=16.0, start=0.0):
    # Integrate independently with a dense midpoint rule and long exposures.
    t = T0 + np.arange(start, start + days, 1 / 80)
    exp = np.full(len(t), 0.01)
    cycle = np.rint((t - EPOCH) / (P / 2)).astype(int)
    offset = t - EPOCH - (P / 2) * cycle
    dt = offset[:, None] + exp[:, None] * ((np.arange(200) + 0.5) / 200 - 0.5)
    template = np.clip((0.5 - abs(dt) / D) / 0.2, 0.0, 1.0).mean(axis=1)
    depth = np.choose(cycle % 4, [DEPTH, secondary, odd, secondary])
    return LightCurve(
        Source("source"),
        t,
        (1 - depth * template) * 500.0,
        np.full(len(t), 0.5),
        np.full(len(t), "F146"),
        exp * 86400,
        np.zeros(len(t), np.uint32),
        "BJD_TDB",
    )


def family(curve):
    return np.rint((curve.time - EPOCH) / (P / 2)).astype(int) % 4


class EclipseLimitsTests(unittest.TestCase):
    def test_noiseless_transit_depth_units_and_conditional_power(self):
        result = eclipse_limits(observations(), ephemeris())
        self.assertEqual(result["scope"], "observed")
        self.assertEqual(result["status"], "measured")
        self.assertEqual(result["red_noise_factor"], 1.0)
        self.assertGreater(result["red_noise_bins"], 8)
        for name in ["even", "odd"]:
            self.assertAlmostEqual(result[name]["depth"], DEPTH, places=8)
            self.assertEqual(result[name]["event_count"], 4)
            self.assertAlmostEqual(result[name]["effective_events"], 4)
        for name, threshold, q in [("secondary", 6.0, 0.95), ("odd_even", 3.5, 0.975)]:
            row = result[name]
            self.assertAlmostEqual(row["depth"], 0, places=10)
            self.assertEqual(row["event_count"], 8)
            self.assertEqual(row["events_in_span"], 8)
            self.assertEqual(row["events_sampled"], 8)
            self.assertGreater(row["points"], 16)
            self.assertGreater(row["baseline_points"], 32)
            self.assertFalse(row["above_threshold"])
            self.assertAlmostEqual(
                row["upper_95"], NormalDist().inv_cdf(q) * row["depth_err"]
            )
            self.assertAlmostEqual(
                row["sensitivity_90"] / row["depth_err"] - threshold,
                NormalDist().inv_cdf(0.90),
            )
            for key in ["upper_95", "sensitivity_90"]:
                self.assertAlmostEqual(row[key + "_ppm"], row[key] * 1e6)
                self.assertAlmostEqual(row[key + "_fraction_primary"], row[key] / DEPTH)
        self.assertEqual(result["odd_even"]["period_days"], 2 * P)
        self.assertEqual(result["secondary"]["period_days"], P)
        self.assertEqual(result["secondary"]["phase"], 0.5)
        json.dumps(result, allow_nan=False)

    def test_binary_and_alias_are_separate_hypotheses(self):
        c = observations(secondary=0.0032, odd=0.0041)
        result = eclipse_limits(c, ephemeris())
        self.assertAlmostEqual(result["secondary"]["depth"], 0.0032, places=8)
        self.assertAlmostEqual(result["odd_even"]["depth"], 0.0039, places=8)
        self.assertTrue(result["secondary"]["above_threshold"])
        self.assertTrue(result["odd_even"]["above_threshold"])
        # Reindexing the same ephemeris flips parity. The absolute limit is invariant.
        shifted = eclipse_limits(c, ephemeris(epoch=EPOCH + P))
        self.assertAlmostEqual(shifted["odd_even"]["depth"], -0.0039, places=8)
        self.assertAlmostEqual(
            shifted["odd_even"]["upper_95"], result["odd_even"]["upper_95"]
        )
        self.assertAlmostEqual(shifted["secondary"]["depth"], 0.0032, places=8)

    def test_weak_alias_below_threshold_can_have_poor_precision(self):
        primary = 0.00125
        c = observations(odd=DEPTH - 0.00045)
        c = replace(c, flux=500 + (c.flux - 500) * primary / DEPTH)
        result = eclipse_limits(c, ephemeris(depth=primary))
        contrast = result["odd_even"]
        self.assertFalse(contrast["above_threshold"])
        self.assertGreater(contrast["sensitivity_90_fraction_primary"], 1.0)
        self.assertGreater(contrast["upper_95_fraction_primary"], 0.5)
        self.assertLess(abs(contrast["snr"]), 1)
        self.assertAlmostEqual(result["secondary"]["depth"], 0)
        self.assertNotIn("classification", result)

    def test_brightening_cannot_force_upper_bound_to_zero(self):
        r = eclipse_limits(observations(secondary=-0.008), ephemeris())
        sec = r["secondary"]
        self.assertEqual(r["status"], "partial")
        self.assertLess(sec["snr"], -6)
        self.assertFalse(sec["above_threshold"])
        self.assertIn("brightening", sec["reason"])
        self.assertIsNone(sec["upper_95"])
        self.assertIsNone(sec["sensitivity_90"])
        sec = eclipse_limits(observations(secondary=-0.0001), ephemeris())["secondary"]
        self.assertLess(sec["snr"], 0)
        self.assertAlmostEqual(
            sec["upper_95"] / sec["depth_err"], NormalDist().inv_cdf(0.95)
        )

    def test_missing_half_phase_and_one_sided_baseline(self):
        c = observations()
        secondary = family(c) % 2 == 1
        missing = c.subset(~secondary)
        r = eclipse_limits(missing, ephemeris())
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["odd_even"]["status"], "measured")
        self.assertEqual(r["secondary"]["events_sampled"], 0)
        self.assertIsNone(r["secondary"]["upper_95"])
        self.assertIsNone(r["secondary"]["sensitivity_90_fraction_primary"])
        # Profile samples survive, but every trailing baseline is masked.
        offset = c.time - EPOCH - np.rint(c.time - EPOCH)
        flagged = replace(c, quality=(secondary & (offset > 0.06)).astype(np.uint32))
        row = eclipse_limits(flagged, ephemeris())["secondary"]
        self.assertEqual(row["events_sampled"], 8)
        self.assertEqual(row["event_count"], 0)
        self.assertIn("both sides", row["reason"])
        self.assertIsNone(row["depth_err"])

    def test_previous_candidates_and_bad_filters_are_excluded(self):
        c = observations(secondary=0.008)
        old = {"epoch": EPOCH + P / 2, "duration_hours": 24 * D, "period_days": P}
        r = eclipse_limits(c, ephemeris(previous_windows=[old]))
        self.assertGreater(r["excluded_points"], 0)
        self.assertIsNone(r["secondary"]["depth"])
        self.assertIsNone(
            eclipse_limits(c, ephemeris(band="F062"))["secondary"]["depth"]
        )
        other_band = replace(c, band=np.where(family(c) == 2, "F062", "F146"))
        r = eclipse_limits(other_band, ephemeris())
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["even"]["status"], "measured")
        self.assertIsNone(r["odd"]["upper_95"])
        self.assertIsNone(r["odd_even"]["depth"])
        self.assertIn("odd series", r["odd_even"]["reason"])

    def test_unequal_errors_use_both_parities_and_propagate(self):
        c = observations(odd=0.006)
        noisy = replace(c, error=np.where(family(c) == 2, 10 * c.error, c.error))
        r = eclipse_limits(noisy, ephemeris())
        self.assertAlmostEqual(r["odd_even"]["depth"], 0.002, places=8)
        self.assertGreater(r["odd"]["depth_err"], 9 * r["even"]["depth_err"])
        self.assertAlmostEqual(
            r["odd_even"]["depth_err"],
            math.hypot(r["odd"]["depth_err"], r["even"]["depth_err"]),
        )
        self.assertFalse(r["odd_even"]["above_threshold"])
        self.assertTrue(eclipse_limits(c, ephemeris())["odd_even"]["above_threshold"])

    def test_red_noise_raises_limit_and_short_baselines_withhold_it(self):
        c = observations()
        drift = 1.0 * np.sin((c.time - T0) * 2 * np.pi / 0.39)
        r = eclipse_limits(replace(c, flux=c.flux + drift), ephemeris())
        self.assertGreater(r["red_noise_factor"], 1.5)
        self.assertGreater(
            r["secondary"]["depth_err"],
            eclipse_limits(c, ephemeris())["secondary"]["depth_err"],
        )
        r = eclipse_limits(observations(start=1.22, days=0.56), ephemeris())
        self.assertLess(r["red_noise_bins"], 8)
        self.assertIsNone(r["red_noise_factor"])
        self.assertEqual(r["secondary"]["event_count"], 1)
        self.assertIn("noise", r["secondary"]["reason"])
        self.assertIsNone(r["secondary"]["upper_95"])

    def test_independent_later_data_only_no_refit_or_prior_leakage(self):
        c = observations(days=32, secondary=0.004)
        prior = c.time < T0 + 16
        changed = replace(c, flux=np.where(prior, 500, c.flux))
        s = ephemeris(
            fits={
                "trapezoid": {
                    "ingress_fraction": 0.2,
                    "timing_cov_days2": [[1e-7, 0], [0, 0.00001]],
                }
            }
        )
        baseline = eclipse_limits(changed, s)
        self.assertAlmostEqual(baseline["secondary"]["depth"], 0)
        held = eclipse_limits(changed, s, later=True)
        self.assertEqual(held["scope"], "later")
        self.assertEqual(held["usable"], int((~prior).sum()) - 1)
        self.assertAlmostEqual(held["secondary"]["depth"], 0.004, places=8)
        self.assertEqual(held, eclipse_limits(c.subset(~prior), s, later=True))
        self.assertGreater(held["timing_3sigma_hours"], 0.5 * s["duration_hours"])
        self.assertTrue(any("half an eclipse" in flag for flag in held["flags"]))
        empty = eclipse_limits(c.subset(prior), s, later=True)
        self.assertEqual(empty["status"], "unavailable")
        self.assertIsNone(empty["odd_even"]["sensitivity_90"])
        json.dumps(empty, allow_nan=False)

    def test_duplicated_samples_and_exposures_straddling_cutoff(self):
        c = observations(start=16)
        repeated = c.subset(np.repeat(np.arange(len(c.time)), 2))
        d = eclipse_limits(repeated, ephemeris(), later=True)
        r = eclipse_limits(c, ephemeris(), later=True)
        self.assertEqual(d["repeated_times"], r["usable"])
        self.assertEqual(d["secondary"], r["secondary"])
        # The extra, apparently precise exposure overlaps the discovery
        # window and must be removed before choosing between equal timestamps.
        dup = c.subset(np.r_[0, 1, 1, np.arange(2, len(c.time))])
        dup.error[1] = 0.001
        dup.flux[1] = 1000
        dup.exposure_s[1] = 3000
        self.assertEqual(eclipse_limits(dup, ephemeris(), later=True), r)
        no_cutoff = eclipse_limits(c, ephemeris(baseline_end=None), later=True)
        self.assertIn("cutoff", no_cutoff["reason"])

    def test_sparse_visits_report_missing_events_and_single_window(self):
        c = observations()
        first_only = (family(c) % 2 == 0) | (c.time < T0 + 2)
        r = eclipse_limits(c.subset(first_only), ephemeris())
        half = r["secondary"]
        self.assertEqual(half["event_count"], 1)
        self.assertGreater(half["events_in_span"], half["events_sampled"])
        self.assertTrue(any("Only one" in f for f in half["flags"]))
        missing = eclipse_limits(c, ephemeris(fits={}))
        self.assertEqual(missing["ingress_fraction"], 0.06)
        self.assertTrue(any("assumed" in f for f in missing["flags"]))
        unresolved = ephemeris(
            fits={"trapezoid": {"ingress_fraction": 0.2, "timing_cov_days2": [[]]}}
        )
        fixed = eclipse_limits(c, unresolved)
        self.assertEqual(fixed["status"], "measured")
        self.assertIsNone(fixed["timing_3sigma_hours"])
        self.assertTrue(any("Timing uncertainty" in f for f in fixed["flags"]))

    def test_excess_event_scatter_inflates_conditional_uncertainty(self):
        c = observations(secondary=0.002)
        alternate = observations(secondary=0.006)
        varying = replace(c, flux=np.where(family(c) == 1, alternate.flux, c.flux))
        row = eclipse_limits(varying, ephemeris())["secondary"]
        self.assertGreater(row["scatter_factor"], 2)
        self.assertGreater(
            row["depth_err"],
            2 * eclipse_limits(c, ephemeris())["secondary"]["depth_err"],
        )
        self.assertTrue(any("scatter" in note for note in row["flags"]))

    def test_invalid_or_nonperiodic_data_never_create_limits(self):
        c = observations()
        for overrides in [
            {"kind": "single_dip", "period_days": None},
            {"time_system": "JD_UTC"},
            {"source_id": "another"},
            {"duration_hours": 48},
            {"depth": 0},
            {"period_days": np.nan},
            {"fits": {"trapezoid": {"ingress_fraction": 0.8}}},
            {"fits": None},
            {"previous_windows": [None]},
        ]:
            with self.subTest(overrides=overrides):
                r = eclipse_limits(c, ephemeris(**overrides))
                self.assertEqual(r["status"], "unavailable")
                self.assertTrue(r["reason"])
                self.assertIsNone(r["odd_even"]["upper_95"])
                self.assertIsNone(r["secondary"]["above_threshold"])
                json.dumps(r, allow_nan=False)
        diff = replace(c, flux=c.flux - 500, flux_kind="difference")
        self.assertIn("reference flux", eclipse_limits(diff, ephemeris())["reason"])
        restored = replace(diff, reference_flux=np.full(len(c.time), 500))
        self.assertAlmostEqual(
            eclipse_limits(restored, ephemeris())["even"]["depth"], DEPTH, places=8
        )

    def test_real_search_output_kept_frozen(self):
        c = observations(secondary=0.001)
        s = search_transits(c, config=TransitConfig(physical_fit=False, max_signals=1))[
            "signals"
        ][0]
        before = json.dumps(s, sort_keys=True)
        r = eclipse_limits(c, s)
        self.assertEqual(r["status"], "measured")
        self.assertAlmostEqual(r["secondary"]["depth"], 0.001, delta=0.0001)
        self.assertEqual(json.dumps(s, sort_keys=True), before)


if __name__ == "__main__":
    unittest.main()
