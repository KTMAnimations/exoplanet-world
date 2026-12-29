"""Offline, fixed-seed tests of the challenge generator and both real searches."""

from __future__ import annotations

import csv
import importlib.util
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.roman.benchmark import (
    BenchmarkConfig,
    demo_curve,
    demo_curves,
    replay_case,
    run_benchmark,
)
from app.roman.benchmark_metrics import coverage, match, summarize
from app.roman.benchmark_signals import inject, synthetic_background
from app.roman.models import LightCurve, Source


class InjectionTests(unittest.TestCase):
    def test_validation(self):
        for invalid in (
            {"seed": -1},
            {"trials": 0},
            {"days": np.nan},
            {"days": 0},
            {"scenarios": ()},
            {"scenarios": ("bogus",)},
            {"include_pixels": 1},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                BenchmarkConfig(**invalid)

    def test_replay_and_masked_samples(self):
        base = synthetic_background("transit", seed=1420, index=0, days=14.0)
        injected, truth = inject(base, "transit", seed=1420, index=0)
        np.testing.assert_array_equal(injected.flux, demo_curve().flux)
        np.testing.assert_array_equal(
            injected.flux[~base.valid], base.flux[~base.valid]
        )
        np.testing.assert_array_equal(injected.error, base.error)
        self.assertTrue(injected.metadata["synthetic"])
        self.assertIsNone(injected.source.ra_deg)
        self.assertGreater(truth["ideal_white_snr"], 20)
        self.assertNotIn("period_days", injected.metadata)
        self.assertTrue(np.all(injected.flux <= base.flux + 1e-14))
        self.assertGreater(len(np.unique(injected.band)), 1)
        self.assertGreater(np.sum(~injected.valid), 0)
        self.assertNotEqual(injected.source_id, demo_curve(seed=283).source_id)

    def test_signed_reference_and_mixed_quality(self):
        base = demo_curve("noise", days=5)
        reference = np.linspace(0.8, 1.1, len(base.time))
        signed = replace(
            base,
            flux_kind="difference",
            reference_flux=reference,
            flux=base.flux - reference,
        )
        a, truth = inject(base, "transit", seed=42, index=0)
        b, other = inject(signed, "transit", seed=42, index=0)
        np.testing.assert_allclose(a.flux, b.direct_flux, atol=1e-14, rtol=0)
        self.assertAlmostEqual(truth["depth"], other["depth"])
        np.testing.assert_array_equal(b.quality, signed.quality)
        np.testing.assert_array_equal(b.reference_flux, reference)
        np.testing.assert_array_equal(b.exposure_id, signed.exposure_id)
        with self.assertRaisesRegex(ValueError, "reference"):
            inject(replace(signed, reference_flux=None), "short_lens", seed=42, index=0)
        reference[base.valid.nonzero()[0][0]] = np.nan
        c, _ = inject(signed, "short_lens", seed=42, index=0)
        self.assertTrue(np.isfinite(c.flux).all())

    def test_excludes_uninjected_auxiliary_flux_from_vetting(self):
        base = demo_curve("noise", days=2)
        extra = {"aperture_flux": base.flux, "raw_flux": base.flux, "x_px": base.time}
        observed = replace(base, extras=extra)
        curve, _ = inject(observed, "short_lens", seed=42, index=0)
        self.assertEqual(set(curve.extras), {"x_px"})
        control, _ = inject(observed, "noise", seed=42, index=0)
        self.assertEqual(set(control.extras), set(extra))

    def test_block_control_preserves_standardized_residual_distribution(self):
        base = demo_curve("noise", days=4)
        control, truth = inject(base, "correlated_noise", seed=42, index=1)
        self.assertTrue(truth["block_shuffle"])
        self.assertFalse(np.array_equal(base.flux, control.flux))
        np.testing.assert_array_equal(base.time, control.time)
        np.testing.assert_array_equal(base.flux[~base.valid], control.flux[~base.valid])
        for band in np.unique(base.band):
            use = base.valid & (base.band == band)
            level = np.median(base.flux[use])
            original = (base.flux[use] - level) / base.error[use]
            shuffled = (control.flux[use] - level) / base.error[use]
            np.testing.assert_allclose(np.sort(original), np.sort(shuffled), atol=1e-11)

    def test_partial_lenses_and_dilution(self):
        base = demo_curve("noise", days=14)
        for scenario, side in (("lens_rising", "after"), ("lens_falling", "before")):
            curve, truth = inject(base, scenario, seed=7, index=0)
            audit = coverage(curve, truth)
            self.assertEqual(audit[side], 0)
            self.assertFalse(audit["covered"])
        _, bright = inject(base, "microlensing", seed=7, index=2)
        _, faint = inject(base, "faint_lens", seed=7, index=2)
        self.assertEqual(faint["epoch"], bright["epoch"])
        self.assertLess(faint["centered_white_snr"], faint["ideal_white_snr"])
        self.assertLess(faint["centered_white_snr"], bright["centered_white_snr"] / 100)

    @unittest.skipUnless(
        importlib.util.find_spec("VBMicrolensing"), "VBMicrolensing unavailable"
    )
    def test_binary_lenses_have_opposite_residuals_and_physical_scales(self):
        base = demo_curve("noise", days=5)
        for name, sign in (("binary_dip", -1), ("binary_bump", 1)):
            curve, truth = inject(base, name, seed=1420, index=0)
            repeat, _ = inject(base, name, seed=1420, index=0)
            np.testing.assert_array_equal(curve.flux, repeat.flux)
            feature = truth["anomaly"]
            self.assertEqual(feature["sign"], "negative" if sign < 0 else "positive")
            self.assertGreater(feature["duration_hours"], 1)
            use = base.valid & (base.band == "F146")
            index = np.argmin(abs(base.time[use] - feature["epoch"]))
            tau = (base.time[use][index] - truth["epoch"]) / truth["t_e_days"]
            u = np.hypot(tau, truth["u0"])
            pspl = (u * u + 2) / (u * np.sqrt(u * u + 4))
            injected = (curve.flux[use][index] - base.flux[use][index]) / np.median(
                base.flux[use]
            )
            observed = injected / truth["source_fraction"] - (pspl - 1)
            self.assertGreater(sign * observed, 0.1)


class MatchingTests(unittest.TestCase):
    def setUp(self):
        self.truth = {
            "family": "transit",
            "epoch": 61000.0,
            "period_days": 2.0,
            "duration_hours": 2.4,
            "depth": 0.01,
        }
        self.window = {
            "covered": True,
            "first_cycle": 0,
            "last_cycle": 4,
            "resolved_cycles": [0, 1, 4],
        }
        self.signal = {
            "kind": "transit",
            "epoch": 61002.0,
            "period_days": 2.0,
            "event_count": 3,
            "period_err_days": 0.0001,
            "epoch_err_days": 0.01,
        }

    def test_masking_repeats_and_passbands_do_not_create_coverage(self):
        t = 61000 + np.repeat([0, 2, 4, 6], 3) + np.tile([-0.02, 0, 0.02], 4)
        t[1] = t[0]
        band = np.full(len(t), "F146")
        band[3] = "F087"
        curve = LightCurve(
            Source("coverage"),
            t,
            np.ones_like(t),
            np.ones_like(t),
            band,
            np.full_like(t, 66),
            np.arange(len(t)) == 7,
            "MJD_UTC",
        )
        audit = coverage(curve, self.truth)
        self.assertEqual(audit["valid"], 11)
        self.assertEqual(audit["event_count"], 1)
        self.assertEqual(audit["partial_events"], 3)
        self.assertEqual(audit["resolved_cycles"], [3])
        self.assertFalse(audit["covered"])

    def test_period_epoch_alias_and_lost_cycles(self):
        for period, epoch, count, expected in (
            (2.0, 61008, 3, "strict"),
            (1.0, 61001, 6, "alias"),
            (4.0, 61002, 3, "alias"),
            (2.0, 61003, 3, "period_only"),
            (2.0, 61002, 2, "few_events"),
            (1.2, 61002, 6, "miss"),
        ):
            with self.subTest(period=period, epoch=epoch):
                candidate = dict(
                    self.signal, period_days=period, epoch=epoch, event_count=count
                )
                self.assertEqual(
                    match(self.truth, self.window, [candidate])["class"], expected
                )
        wide = dict(self.window, last_cycle=80)
        drift = dict(self.signal, period_days=2.001)
        self.assertEqual(match(self.truth, wide, [drift])["class"], "period_only")
        dip = {"kind": "single_dip", "epoch": 61004.0}
        self.assertEqual(match(self.truth, self.window, [dip])["class"], "miss")
        dip["epoch"] = 61008.0
        self.assertEqual(match(self.truth, self.window, [dip])["class"], "single_event")

    def test_anomaly_requires_lens_sign_and_timing(self):
        truth = {
            "family": "lens",
            "epoch": 61000.0,
            "t_e_days": 2,
            "duration_hours": 24,
            "anomaly": {"epoch": 60999.0, "duration_hours": 3, "sign": "negative"},
        }
        for sign, epoch, expected in (
            ("negative", 60999.01, True),
            ("positive", 60999.01, False),
            ("negative", 60999.5, False),
        ):
            lens = {
                "kind": "microlensing",
                "epoch": 61000.0,
                "duration_hours": 24,
                "anomalies": [{"epoch": epoch, "sign": sign}],
            }
            self.assertEqual(match(truth, {}, [lens])["anomaly_match"], expected)
            lens["epoch"] = 61001.0
            self.assertEqual(match(truth, {}, [lens])["class"], "miss")

    def test_wilson_limits_and_empty_denominators(self):
        control = {
            "truth": {"family": "control"},
            "scenario": "noise",
            "search_seconds": 0.1,
            "status": "ok",
            "signals": [],
        }
        cases = [control, control, {"status": "unavailable", "scenario": "short_lens"}]
        summary = summarize(cases, synthetic=True)
        self.assertEqual(summary["unavailable"], 1)
        self.assertIsNone(summary["lens_recovery"]["rate"])
        self.assertIsNone(summary["lens_recovery"]["ci95"])
        self.assertEqual(summary["control_alerts"]["total"], 2)
        self.assertEqual(summary["control_alerts"]["rate"], 0)
        self.assertAlmostEqual(summary["control_alerts"]["ci95"][1], 0.65761977)
        self.assertIsNone(summarize(cases, synthetic=False)["control_alerts"]["ci95"])


class BenchmarkTests(unittest.TestCase):
    def test_live_search_and_json_contract(self):
        progress = []
        result = run_benchmark(
            config=BenchmarkConfig(trials=3), progress=progress.append
        )
        json.dumps(result, allow_nan=False)
        self.assertEqual(len(progress), 3)
        self.assertEqual(len(result["cases"]), 3)
        self.assertEqual(result["summary"]["transit_recovery"]["count"], 1)
        self.assertEqual(result["summary"]["lens_recovery"]["count"], 1)
        self.assertEqual(result["summary"]["supported_lens_recovery"]["count"], 1)
        rates = result["summary"]["lens_characterization"]
        self.assertEqual(rates["classified_timescale"]["count"], 1)
        self.assertEqual(rates["correct_among_classified"]["total"], 1)
        self.assertEqual(result["summary"]["control_alerts"]["count"], 0)
        self.assertEqual(result["summary"]["transit_alerts_on_lenses"]["count"], 0)
        self.assertEqual(result["summary"]["lens_alerts_on_transits"]["count"], 0)
        self.assertEqual(
            result["summary"]["lens_characterization"]["correct_timescale_class"][
                "count"
            ],
            1,
        )
        self.assertLess(abs(result["cases"][0]["match"]["depth_relative_error"]), 0.3)
        self.assertEqual(result["pixel_tests"], [])
        self.assertEqual(result["summary"]["completed"], 3)
        demo_ids = [curve.source_id for curve in demo_curves()]
        self.assertEqual(demo_ids, [r["source_id"] for r in result["cases"][:2]])
        replayed = replay_case(json.loads(json.dumps(result)), 1)
        np.testing.assert_array_equal(replayed.flux, demo_curve("microlensing").flux)

    def test_preexisting_signal_cannot_earn_credit(self):
        base = demo_curve()
        original = base.flux.copy()
        result = run_benchmark([base], config=BenchmarkConfig(trials=1))
        self.assertEqual(result["cases"][0]["match"]["class"], "strict")
        self.assertTrue(result["cases"][0]["confounded"])
        self.assertEqual(result["summary"]["transit_recovery"]["count"], 0)
        self.assertIsNone(result["summary"]["transit_recovery"]["ci95"])
        self.assertEqual(len(result["baseline_searches"]), 1)
        np.testing.assert_array_equal(base.flux, original)
        recovered = replay_case(result, 0, background=base)
        self.assertTrue(recovered.metadata["synthetic"])
        self.assertFalse(np.shares_memory(recovered.time, base.time))
        with self.assertRaisesRegex(ValueError, "background"):
            replay_case(result, 0, background=replace(base, flux=base.flux + 0.001))
        result["cases"][0]["trial_sha256"] = "changed"
        with self.assertRaisesRegex(ValueError, "measurements differ"):
            replay_case(result, 0, background=base)

    def test_supplied_hosts_sample_without_replacement(self):
        base = demo_curve("noise", days=0.5)
        curves = [replace(base, source=Source(f"row-{i}")) for i in range(5)]
        config = BenchmarkConfig(trials=10, scenarios=("noise",))
        report = run_benchmark(curves, config=config)
        assignments = [r["background_index"] for r in report["cases"]]
        self.assertEqual(sorted(assignments[:5]), list(range(5)))
        self.assertEqual(sorted(assignments[5:]), list(range(5)))
        self.assertEqual(report["summary"]["backgrounds_sampled"], 5)
        self.assertIsNone(report["summary"]["control_alerts"]["ci95"])

    def test_unavailable_case_and_csv(self):
        base = replace(
            demo_curve(days=2), source=Source("=formula"), flux_kind="difference"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "trials.csv"
            result = run_benchmark(
                [base], config=BenchmarkConfig(trials=1), csv_path=path
            )
            self.assertEqual(result["summary"]["completed"], 0)
            self.assertEqual(result["summary"]["unavailable"], 1)
            self.assertIsNone(result["summary"]["transit_recovery"]["rate"])
            with path.open(encoding="utf-8") as fh:
                (row,) = list(csv.DictReader(fh))
            self.assertEqual(row["source_id"], "'=formula")
            self.assertEqual(row["status"], "unavailable")
            self.assertIn("reference", row["reason"])

    def test_cancel_and_search_failures_propagate(self):
        def cancel():
            raise ValueError("Canceled")

        with self.assertRaisesRegex(ValueError, "Canceled"):
            run_benchmark(cancel=cancel)
        with patch(
            "app.roman.transit.search_transits", side_effect=RuntimeError("Broken")
        ):
            with self.assertRaisesRegex(RuntimeError, "Broken"):
                run_benchmark(config=BenchmarkConfig(trials=1))

    def test_pixel_challenges(self):
        result = run_benchmark(
            config=BenchmarkConfig(trials=1, scenarios=("noise",), include_pixels=True)
        )
        json.dumps(result, allow_nan=False)
        images = {p["scenario"]: p for p in result["pixel_tests"]}
        self.assertEqual(len(images), 4)
        self.assertEqual(result["summary"]["pixel_localizations"]["count"], 4)
        for name, item in images.items():
            with self.subTest(name=name):
                self.assertTrue(item["localization_matches"], item["localization"])
                self.assertLess(item["nearest_detection_px"], 0.1)
                self.assertLess(item["neighbor_nearest_detection_px"], 0.15)
                self.assertAlmostEqual(
                    item["target_measured"]["depth"], item["target_depth"], delta=0.005
                )
                self.assertAlmostEqual(
                    item["neighbor_measured"]["depth"],
                    item["neighbor_depth"],
                    delta=0.012,
                )
        self.assertEqual(
            images["neighbor_eclipse"]["blind_localization"]["status"], "off_target"
        )
