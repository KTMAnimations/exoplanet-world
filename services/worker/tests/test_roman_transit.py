"""Transit search, validation controls and frozen follow-up on synthetic measurements."""

from __future__ import annotations

import importlib.util
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

import numpy as np

from app.roman.models import LightCurve, Source
from app.roman.transit import (
    TransitConfig,
    calibrate_transit,
    check_predictions,
    refine_transit,
    search_transits,
    transit_series,
)
from app.roman.transit_fit import trapezoid
from app.roman.transit_vetting import prediction


T0 = 2462000.0
ORBIT = (2.13, 0.77, 2.54, 0.005)
QUICK = TransitConfig(physical_fit=False, max_signals=1)


def series(
    *signals,
    days=14.0,
    seed=42,
    start=0.0,
    time=None,
    noise=0.001,
    trend=0.003,
    cadence=12.1,
):
    """Independent finite-exposure integration of triangular or flattened events."""
    rng = np.random.default_rng(seed)
    t = (
        np.arange(start, start + days, cadence / 1440.0)
        if time is None
        else np.asarray(time)
    )
    t = t + rng.uniform(-0.0001, 0.0001, len(t))
    n = len(t)
    error = rng.uniform(0.85, 1.2, n) * noise
    exposure = rng.uniform(50.0, 70.0, n)
    y = np.ones(n)
    for period, epoch, duration, depth in signals:
        dt = (
            t[:, None]
            - epoch
            + exposure[:, None] * np.linspace(-0.5, 0.5, 17) / 86400.0
        )
        if period:
            dt = (dt + 0.5 * period) % period - 0.5 * period
        magnitude = np.clip((0.5 - abs(dt) * 24.0 / duration) / 0.12, 0.0, 1.0)
        y -= depth * magnitude.mean(axis=1)
    y *= 1.0 + trend * np.sin(2.0 * np.pi * t / 6.7)
    y += rng.normal(0.0, error)
    return LightCurve(
        Source("test", metadata={"radius_solar": 1.0, "mass_solar": 1.0}),
        t + T0,
        y,
        error,
        np.full(n, "F146"),
        exposure,
        np.zeros(n, np.uint32),
        "BJD_TDB",
    )


def first(curve, config=QUICK):
    result = search_transits(curve, config=config)
    if not result["signals"]:
        raise AssertionError(result["diagnostics"])
    return result["signals"][0]


class SearchTests(unittest.TestCase):
    def test_period_epoch_depth_and_replay(self):
        c = series(ORBIT)
        before = c.flux.copy()
        signal = first(c)
        self.assertEqual(signal["kind"], "transit")
        self.assertEqual(signal["event_count"], 7)
        self.assertAlmostEqual(signal["period_days"], ORBIT[0], delta=0.001)
        self.assertAlmostEqual(signal["epoch"], T0 + ORBIT[1], delta=0.004)
        self.assertAlmostEqual(signal["depth"], ORBIT[3], delta=0.0006)
        self.assertAlmostEqual(signal["duration_hours"], ORBIT[2], delta=0.28)
        self.assertGreater(signal["snr"], 25.0)
        self.assertGreater(signal["period_err_days"], 0.0)
        self.assertGreater(signal["epoch_err_days"], 0.0)
        self.assertGreater(signal["depth_err"], 0.0)
        self.assertGreaterEqual(signal["vetting"]["timed_events"], 3)
        self.assertEqual(signal["fits"]["physical"]["status"], "not_evaluated")
        self.assertEqual(len(signal["predictions"]), 5)
        self.assertGreater(signal["predictions"][0]["epoch"], signal["baseline_end"])
        serialized = json.loads(json.dumps(signal, allow_nan=False))
        data = transit_series(c, serialized)
        np.testing.assert_array_equal(data["time"], c.time[data["index"]])
        np.testing.assert_allclose(data["trend"] * data["flux"], c.flux)
        self.assertLess(np.median(abs(data["model"] - data["flux"])), 0.001)
        self.assertLess(np.min(data["model"]), 0.996)
        np.testing.assert_array_equal(before, c.flux)
        self.assertEqual(serialized, first(c))

    def test_two_real_signals_and_prior_masks(self):
        c = series(ORBIT, (3.78, 0.38, 2.9, 0.0037))
        result = search_transits(c, config=replace(QUICK, max_signals=3))
        self.assertEqual(len(result["signals"]), 2)
        a, b = result["signals"]
        self.assertAlmostEqual(a["period_days"], 2.13, delta=0.002)
        self.assertAlmostEqual(b["period_days"], 3.78, delta=0.005)
        self.assertEqual(len(b["previous_windows"]), 1)
        self.assertTrue(np.all(np.isfinite(transit_series(c, b)["model"])))
        fresh = series(
            ORBIT, (3.78, 0.38, 2.9, 0.0037), start=14.0, days=14.0, seed=812
        )
        follow = check_predictions(fresh, b)
        self.assertEqual(follow["status"], "measured")
        self.assertGreater(follow["prior_masked_points"], 0)
        self.assertGreater(follow["snr"], 7.0)

    def test_sparse_crossings_and_no_invented_period(self):
        pair = first(series((8.25, 0.6, 2.7, 0.003)))
        self.assertEqual(pair["event_count"], 2)
        self.assertAlmostEqual(pair["period_days"], 8.25, delta=0.01)
        self.assertIn("Only two", " ".join(pair["flags"]))
        self.assertTrue(
            any(abs(row["period_days"] - 4.125) < 0.01 for row in pair["aliases"])
        )
        c = series((None, 4.42, 3.1, 0.006))
        single = first(c)
        self.assertEqual(single["kind"], "single_dip")
        self.assertEqual(single["event_count"], 1)
        self.assertIsNone(single["period_days"])
        self.assertIsNone(single["vetting"]["secondary_snr"])
        self.assertFalse(single["predictions"])
        self.assertFalse(
            search_transits(c, config=replace(QUICK, single_dips=False))["signals"]
        )
        self.assertEqual(check_predictions(c, single)["status"], "not_evaluated")

    def test_partial_day_can_support_one_resolved_dip(self):
        result = search_transits(
            series((None, 0.17, 1.3, 0.01), days=0.32), config=QUICK
        )
        self.assertEqual(result["signals"][0]["kind"], "single_dip")
        self.assertIn("periodic_skipped", result["diagnostics"]["passes"][0])
        self.assertIsNone(result["signals"][0]["vetting"]["red_noise_factor"])

    def test_binary_parity_and_secondary(self):
        c = series(ORBIT, (2.13, 1.835, 2.54, 0.003))
        a = first(c)
        self.assertAlmostEqual(a["period_days"], 2.13 / 2.0, delta=0.002)
        self.assertGreater(abs(a["vetting"]["odd_even_sigma"]), 5.0)
        self.assertIn("Odd and even", " ".join(a["flags"]))
        primary = first(c, replace(QUICK, min_period_days=1.9, max_period_days=2.3))
        self.assertGreater(primary["vetting"]["secondary_snr"], 8.0)
        self.assertAlmostEqual(primary["vetting"]["secondary_phase"], 0.5, delta=0.04)

    def test_non_detection_controls(self):
        c = series()
        for value in (-0.3, 0.3):
            f = c.flux.copy()
            f[450] += value
            self.assertFalse(
                search_transits(replace(c, flux=f), config=QUICK)["signals"]
            )
        self.assertFalse(search_transits(c, config=QUICK)["signals"])
        pulse = 0.6 / (1.0 + ((c.time - T0 - 5.2) / 1.1) ** 2) ** 1.5
        bright = replace(c, flux=c.flux + pulse)
        bright = bright.subset(abs(c.time - T0 - 6.5) > 0.08)
        result = search_transits(bright, config=QUICK)
        self.assertGreater(result["diagnostics"]["excluded_bright_points"], 30)
        self.assertFalse(result["signals"])

    def test_recurrent_single_exposure_dropouts(self):
        c = series(days=13.0, trend=0.0001)
        bad = np.searchsorted(c.time, T0 + np.arange(0.5, 12.8, 1.2))
        f = c.flux.copy()
        f[bad] -= 0.2
        result = search_transits(replace(c, flux=f), config=QUICK)
        self.assertFalse(result["signals"])

    def test_smooth_periodic_variability_is_explicit(self):
        c = series(trend=0.0, noise=0.002)
        angle = 2.0 * np.pi * (c.time - T0) / 1.97
        variable = c.flux + 0.014 * (np.sin(angle) + 0.3 * np.sin(2.0 * angle + 0.2))
        signal = first(replace(c, flux=variable))
        comparison = signal["vetting"]["periodic_variation"]
        self.assertGreater(comparison["delta_bic"], 10.0)
        self.assertLess(abs(comparison["snr_after_harmonics"]), 3.0)
        self.assertIn("stellar variability", " ".join(signal["flags"]))

    def test_weak_signal_across_gap_and_rescaled_filter(self):
        c = series((2.13, 0.77, 2.54, 0.0014))
        keep = (c.time < T0 + 5.0) | (c.time > T0 + 8.0)
        c = c.subset(keep)
        c = replace(
            c,
            flux=np.where(c.time < T0 + 5.0, c.flux, c.flux * 1.25),
            error=np.where(c.time < T0 + 5.0, c.error, c.error * 1.25),
        )
        a = first(c)
        self.assertAlmostEqual(a["period_days"], 2.13, delta=0.005)
        self.assertGreater(a["vetting"]["events_unmeasured"], 0)
        self.assertEqual(
            len(np.unique([row["cycle"] for row in a["events"]])), a["event_count"]
        )

    def test_quality_signed_flux_duplicates_and_secondary_band(self):
        c = series(ORBIT, days=9.0)
        index = np.r_[np.arange(len(c.time)), 0]
        c = c.subset(index)
        bad = np.arange(len(index)) % 39 == 3
        flux = np.where(bad, -20.0, c.flux)
        band = np.where(np.arange(len(index)) % 5 == 4, "F087", "F146")
        signed = replace(
            c,
            flux=flux - 1.0,
            quality=bad,
            band=band,
            flux_kind="difference",
            reference_flux=np.ones_like(c.flux),
        )
        out = search_transits(signed, config=QUICK)
        a = out["signals"][0]
        self.assertAlmostEqual(a["period_days"], 2.13, delta=0.004)
        self.assertEqual(a["band"], "F146")
        self.assertEqual(out["diagnostics"]["invalid"], int(bad.sum()))
        self.assertEqual(out["diagnostics"]["repeated_times"], 1)
        self.assertEqual(a["vetting"]["bands"][0]["status"], "measured")
        self.assertFalse(np.any(bad[transit_series(signed, a)["index"]]))
        missing = search_transits(replace(signed, reference_flux=None), config=QUICK)
        self.assertFalse(missing["signals"])
        self.assertIn("reference", missing["diagnostics"]["reason"])

    def test_insufficient_unusable_and_limited_grid(self):
        c = series(days=2.0)
        for blank in (
            c.subset(slice(4)),
            replace(c, quality=np.ones_like(c.quality)),
            replace(c, flux=-np.ones_like(c.flux)),
        ):
            result = search_transits(blank, config=QUICK)
            self.assertFalse(result["signals"])
            self.assertTrue(result["diagnostics"]["reason"])
        reduced = search_transits(c, config=replace(QUICK, max_trial_periods=2))
        self.assertIn("budget", reduced["diagnostics"]["reason"])
        for settings in (
            {"min_period_days": 0.0},
            {"min_snr": np.nan},
            {"max_signals": 0},
            {"limb_darkening": (0.2, -0.5)},
            {"limb_darkening": None},
            {"physical_fit": "false"},
            {"max_period_days": True},
            {"preferred_band": ""},
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                TransitConfig(**settings)


class ModelsAndFollowUp(unittest.TestCase):
    def test_low_snr_timing_grid_rechecks_detection_and_freezes_predictions(self):
        orbit = (*ORBIT[:3], 0.0014)
        c = series(orbit)
        original = first(c, replace(QUICK, refine_timing=False))
        signal = first(c)
        grid = signal["fits"]["timing_grid"]
        self.assertFalse(grid["adopted"])
        self.assertEqual(signal["period_days"], original["period_days"])
        self.assertEqual(signal["predictions"], original["predictions"])
        self.assertEqual(signal["scan_snr"], original["scan_snr"])
        self.assertEqual(grid["reference_period_days"], original["period_days"])
        self.assertEqual(grid["reference_snr"], original["snr"])
        self.assertGreaterEqual(signal["snr"], QUICK.min_snr)
        self.assertGreaterEqual(signal["event_count"], 3)
        self.assertAlmostEqual(signal["period_days"], orbit[0], delta=0.005)
        self.assertTrue(np.all(np.linalg.eigvalsh(grid["timing_cov_days2"]) > 0.0))
        cov = np.array(signal["fits"]["trapezoid"]["timing_cov_days2"])
        self.assertTrue(np.all(np.linalg.eigvalsh(cov) > 0.0))
        for target in signal["predictions"]:
            v = np.array([1.0, target["cycle"]])
            self.assertAlmostEqual(target["epoch_err_days"] ** 2, v @ cov @ v)
        with patch(
            "app.roman.transit.timing_grid", side_effect=AssertionError("refit")
        ):
            held = check_predictions(series(orbit, start=14.0, seed=283), signal)
        self.assertEqual(held["status"], "measured")
        self.assertEqual(held["period_days"], signal["period_days"])
        self.assertEqual(held["epoch"], signal["epoch"])

    def test_timing_grid_only_runs_after_detection_and_within_bounds(self):
        c = series((*ORBIT[:3], 0.0014))
        with patch(
            "app.roman.transit.timing_grid",
            side_effect=AssertionError("unexpected grid"),
        ):
            no_signal = search_transits(
                c, config=replace(QUICK, min_snr=40.0, single_dips=False)
            )
            self.assertFalse(no_signal["signals"])
            audit = no_signal["diagnostics"]["passes"][0]["periodic_scan"]
            self.assertLess(audit["best_coarse_snr"], 40.0)
            self.assertEqual(audit["fine_scans"], 0)
            self.assertIsNone(audit["best_corrected_snr_checked"])
        limits = replace(QUICK, min_period_days=2.129, max_period_days=2.131)
        selected = first(c, limits)
        grid = selected["fits"]["timing_grid"]
        self.assertFalse(grid["adopted"])
        self.assertIn("boundaries", grid["reason"])
        self.assertEqual(
            selected["period_days"],
            first(c, replace(limits, refine_timing=False))["period_days"],
        )

    def test_timing_uncertainty_after_failed_fit_preserves_discovery_ephemeris(self):
        c = series((*ORBIT[:3], 0.0014))
        with patch("app.roman.transit.fit_shape", return_value={"status": "failed"}):
            original = first(c, replace(QUICK, refine_timing=False))
            signal = first(c)
        grid = signal["fits"]["timing_grid"]
        self.assertEqual(grid["reference_fit_status"], "failed")
        self.assertTrue(grid["adopted"])
        self.assertEqual(signal["fits"]["trapezoid"]["status"], "failed")
        self.assertIsNone(original["period_err_days"])
        for name in ("epoch", "period_days", "snr", "event_count", "depth"):
            self.assertEqual(signal[name], original[name])
        delta = np.array(
            [
                grid["epoch"] - signal["epoch"],
                grid["period_days"] - signal["period_days"],
            ]
        )
        moment = np.array(grid["timing_cov_days2"]) + np.outer(delta, delta)
        np.testing.assert_allclose(moment, grid["timing_second_moment_days2"])
        self.assertAlmostEqual(signal["period_err_days"] ** 2, moment[1, 1])
        for target, prior in zip(signal["predictions"], original["predictions"]):
            self.assertEqual(target["epoch"], prior["epoch"])
            v = np.array([1.0, target["cycle"]])
            self.assertAlmostEqual(target["epoch_err_days"] ** 2, v @ moment @ v)

    def test_analytic_exposure_integral(self):
        center = np.linspace(-0.1, 0.1, 41)
        exposure = np.linspace(0.0002, 0.02, len(center))
        td = 0.1
        x = center[:, None] + exposure[:, None] * (np.arange(2000) / 2000.0 - 0.49975)
        numeric = np.mean(np.clip((0.5 - abs(x) / td) / 0.15, 0.0, 1.0), axis=1)
        analytic = trapezoid(center, exposure, 0.0, None, td, 0.15)
        np.testing.assert_allclose(numeric, analytic, atol=1.0e-7)

    @unittest.skipUnless(importlib.util.find_spec("batman"), "batman unavailable")
    def test_physical_model_and_long_exposure_depth_stability(self):
        import batman

        c = series(days=24.0, cadence=29.4, trend=0.0, noise=0.00017)
        params = batman.TransitParams()
        params.t0, params.per, params.rp = T0 + 0.35, 2.325, 0.1
        params.a, params.inc = 7.4, 86.0
        params.ecc, params.w = 0.0, 90.0
        params.u, params.limb_dark = [0.25, 0.2], "quadratic"
        exposure = 0.0202
        model = batman.TransitModel(
            params, c.time, supersample_factor=81, exp_time=exposure
        )
        f = model.light_curve(params) + c.flux - 1.0
        c = replace(c, flux=f, exposure_s=np.full(len(f), 86400.0 * exposure))
        signal = first(c, replace(QUICK, physical_fit=True))
        physical = signal["fits"]["physical"]
        self.assertEqual(physical["status"], "fitted")
        self.assertAlmostEqual(physical["radius_ratio"], params.rp, delta=0.008)
        self.assertAlmostEqual(physical["scaled_axis"], params.a, delta=0.9)
        self.assertGreater(physical["companion_radius_earth"], 9.0)
        self.assertGreater(physical["stellar_density_g_cm3"], 1.0)
        self.assertEqual(physical["exposure_quadrature_order"], 11)
        self.assertLess(
            signal["vetting"]["depth_scatter_chi2"]
            / signal["vetting"]["depth_scatter_dof"],
            4.0,
        )

    def test_forecast_covariance_and_unresolved_timing(self):
        signal = {
            "period_days": 3.2,
            "epoch": T0,
            "duration_hours": 2.0,
            "fits": {
                "trapezoid": {
                    "timing_cov_days2": [[0.0004, -0.00001], [-0.00001, 0.000004]]
                }
            },
        }
        a = prediction(signal, 5)
        self.assertAlmostEqual(a["epoch_err_days"], 0.02)
        self.assertAlmostEqual(a["end"] - a["start"], 2.0 / 24.0 + 0.12, places=7)
        signal["fits"]["trapezoid"]["timing_cov_days2"] = None
        b = prediction(signal, 5)
        self.assertIsNone(b["epoch_err_days"])
        self.assertFalse(b["timing_resolved"])

    def test_frozen_forecast_never_fits_holdout_or_uses_earlier_rows(self):
        c = series(ORBIT)
        prior = first(c)
        saved = json.dumps(prior, sort_keys=True)
        # Include duplicate old data with intentionally corrupted photometry.
        more = series(ORBIT, days=25.0, seed=72)
        y = more.flux.copy()
        y[more.time <= prior["baseline_end"]] += 1.0
        earlier = check_predictions(replace(more, flux=y), prior)
        only_new = check_predictions(
            more.subset(more.time > prior["baseline_end"]), prior
        )
        self.assertEqual(earlier, only_new)
        self.assertEqual(earlier["status"], "measured")
        self.assertGreaterEqual(earlier["event_count"], 4)
        self.assertGreater(earlier["snr"], 20.0)
        self.assertTrue(
            all(row["epoch"] > prior["baseline_end"] for row in earlier["events"])
        )
        blank = check_predictions(series(days=12.0, start=14.0, seed=74), prior)
        self.assertEqual(blank["status"], "measured")
        self.assertLess(blank["snr"], 4.0)
        self.assertLess(blank["contrast_sigma"], -5.0)
        self.assertEqual(json.dumps(prior, sort_keys=True), saved)
        self.assertEqual(check_predictions(c, prior)["status"], "not_evaluated")
        for other in (
            replace(more, time_system="JD_TDB"),
            replace(more, source=Source("other")),
            replace(more, band=np.full(len(more.time), "F213")),
        ):
            self.assertEqual(check_predictions(other, prior)["status"], "not_evaluated")

    def test_targeted_three_seasons(self):
        orbit = (2.7341, 0.723, 2.5, 0.003)
        prior = first(series(orbit))
        windows = np.concatenate(
            [np.arange(d, d + 10.0, 12.1 / 1440.0) for d in (0.0, 366.0, 1095.0)]
        )
        multi = series(orbit, time=windows)
        result = refine_transit(multi, prior, period_window_days=0.004, config=QUICK)
        self.assertEqual(result["diagnostics"]["mode"], "targeted")
        event = result["signals"][0]
        self.assertAlmostEqual(event["period_days"], orbit[0], delta=0.00006)
        self.assertLess(event["period_err_days"], prior["period_err_days"])
        self.assertGreater(event["vetting"]["events_unmeasured"], 300)
        self.assertGreater(event["event_count"], 8)
        with self.assertRaises(ValueError):
            refine_transit(multi, prior, period_window_days=-1.0, config=QUICK)


class CalibrationTests(unittest.TestCase):
    def test_block_calibration_reproducible_and_finite(self):
        c = series((1.12, 0.41, 1.95, 0.005), days=5.0)
        signal = first(c)
        messages = []
        a = calibrate_transit(c, signal, trials=5, seed=9, progress=messages.append)
        b = calibrate_transit(c, json.loads(json.dumps(signal)), trials=5, seed=9)
        self.assertEqual(a, b)
        self.assertEqual(a["status"], "measured")
        self.assertEqual(a["p_value"], (1 + a["exceedances"]) / 6.0)
        self.assertGreaterEqual(a["p_value"], a["resolution"])
        self.assertGreater(a["ci95"][1], 0.1)
        self.assertGreaterEqual(a["blocks"], 8)
        self.assertEqual(a["shuffled_points"], len(c.time))
        self.assertEqual(a["scan_sha256"], signal["scan_sha256"])
        self.assertIn("5/5", messages[-1])
        json.dumps(a, allow_nan=False)

    def test_guardrails_cancellation_and_original_scope(self):
        c = series((1.12, 0.41, 1.95, 0.005), days=5.0)
        signal = first(c)
        other = replace(c, flux=c.flux * 0.99)
        self.assertEqual(
            calibrate_transit(other, signal, trials=1)["status"], "not_evaluated"
        )
        self.assertEqual(
            calibrate_transit(c, signal, trials=1, block_days=2.0)["status"],
            "not_evaluated",
        )
        self.assertEqual(
            calibrate_transit(c, signal, trials=1, config=replace(QUICK, min_snr=5.0))[
                "status"
            ],
            "not_evaluated",
        )
        one = first(series((None, 0.17, 1.3, 0.01), days=0.32))
        self.assertEqual(calibrate_transit(c, one, trials=1)["status"], "not_evaluated")
        for kwargs in (
            {"trials": 0},
            {"trials": True},
            {"seed": -1},
            {"block_days": np.nan},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                calibrate_transit(c, signal, **kwargs)

        def cancel():
            raise InterruptedError("stop")

        with self.assertRaises(InterruptedError):
            calibrate_transit(c, signal, trials=2, cancel=cancel)

    def test_blocks_never_transfer_residuals_across_long_gaps(self):
        from app.roman.transit_calibration import _permutation, _stretches

        t = np.r_[np.arange(0.0, 4.0, 0.01), np.arange(370.0, 374.0, 0.01)]
        groups = _stretches(t, 0.35, 0.25)
        self.assertEqual(len(groups), 2)
        order = _permutation(np.random.default_rng(172), t, groups)
        np.testing.assert_array_equal(np.sort(order), np.arange(len(t)))
        self.assertTrue(np.all(t[order[:400]] < 4.0))
        self.assertTrue(np.all(t[order[400:]] >= 370.0))
        self.assertGreater(np.sum(np.diff(order) == 1), 0.90 * len(t))
        self.assertFalse(np.array_equal(order, np.arange(len(t))))
