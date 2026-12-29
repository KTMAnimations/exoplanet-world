"""Independent analytic and discrete checks of WFI coverage and noise metrics."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from unittest.mock import patch

import numpy as np

from app.roman import coverage
from app.roman.coverage import summarize
from app.roman.models import LightCurve, Source


def curve(minutes, *, name="star", flux=1000.0, band="F146", error=1.0, quality=0):
    t = np.asarray(minutes, dtype=float) / 1440 + 2461420
    n = len(t)
    return LightCurve(
        Source(name),
        t,
        np.broadcast_to(flux, n),
        np.broadcast_to(error, n),
        np.broadcast_to(band, n),
        np.full(n, 66.0),
        np.broadcast_to(quality, n),
        "BJD_TDB",
    )


def period(report, days):
    return next(x for x in report["window"]["periods"] if x["period_days"] == days)


def reference_window(c, days):
    """Enumerate candidate centers directly, without folding observing intervals."""
    t = c.time[c.valid]
    t = t - t[0]
    visits = np.split(t, np.flatnonzero(np.diff(t) > 30 / 1440 + 1e-9) + 1)
    phases = (np.arange(1024) + coverage._rank(c.source_id)[1]) / 1024
    centers = days * (phases[:, None] + np.arange(int(t[-1] / days) + 1))
    covered = np.zeros(centers.shape, dtype=bool)
    for v in visits:
        covered |= (centers - 1 / 24 >= v[0]) & (centers + 1 / 24 < v[-1])
    events = covered.sum(axis=1)
    return int((events >= 2).sum()), int((events >= 3).sum())


class CoverageTests(unittest.TestCase):
    def test_continuous_window_matches_analytic_measure_for_every_period(self):
        # A 68 h visit has a 66 h interval of possible event centers.
        r = summarize([curve(np.arange(0, 68 * 60 + 1, 12))])
        self.assertEqual(r["window"]["phases"], 1024)
        self.assertEqual(r["window"]["duration_hours"], 2.0)
        self.assertEqual(r["window"]["max_gap_minutes"], 30)
        for p in r["window"]["periods"]:
            length = 66 / (24 * p["period_days"])
            for key, k in (("two_fraction", 2), ("three_fraction", 3)):
                self.assertAlmostEqual(
                    p[key], np.clip(length - k + 1, 0, 1), delta=1 / 1024
                )
            self.assertEqual(p["trials"], 1024)
            self.assertLessEqual(p["three_events"], p["two_events"])
        self.assertEqual(period(r, 1)["three_fraction"], 0.75)
        self.assertEqual(period(r, 2)["two_fraction"], 0.375)

    def test_disjoint_visits_and_missing_cycle(self):
        minutes = np.concatenate(
            [day * 1440 + np.arange(0, 301, 10) for day in (0, 1, 2)]
        )
        full = curve(minutes)
        r = summarize([full])
        self.assertEqual(period(r, 1)["two_fraction"], 0.125)
        self.assertEqual(period(r, 1)["three_fraction"], 0.125)
        self.assertEqual(period(r, 0.5)["three_fraction"], 0.25)
        # Flagging a whole cycle, or moving it to another filter, must remove it.
        gap = (minutes >= 1440) & (minutes < 2880)
        for c in (
            replace(full, quality=gap),
            replace(full, band=np.where(gap, "F087", "F146")),
        ):
            report = summarize([c])
            self.assertEqual(period(report, 1)["two_fraction"], 0.125)
            self.assertEqual(period(report, 1)["three_fraction"], 0)
            self.assertEqual(period(report, 2)["two_fraction"], 0.0625)

    def test_irregular_cases_against_explicit_phase_by_cycle_enumeration(self):
        rng = np.random.default_rng(38275)
        for i in range(5):
            times = np.arange(0, 41 * 1440, 12.1)
            masks = (rng.random(times.size) < 0.07) | ((times % 10921) < 5173)
            c = curve(times, name=f"gap-{i}", quality=masks)
            report = summarize([c])
            for p in report["window"]["periods"]:
                self.assertEqual(
                    (p["two_events"], p["three_events"]),
                    reference_window(c, p["period_days"]),
                )

    def test_long_unsupported_intervals_cannot_fill_a_phase(self):
        # No complete cycle in either visit, despite the very long time span.
        visit = np.arange(0, 301, 10)
        report = summarize([curve(np.r_[visit, visit + 500000 * 1440])])
        self.assertEqual(period(report, 1)["two_fraction"], 0.125)
        self.assertEqual(period(report, 1)["three_fraction"], 0)
        # Short bursts with between-burst gaps > 30 min never bracket 2h.
        burst = np.ravel(np.arange(200)[:, None] * 47 + np.arange(5) * 1.368)
        r = summarize([curve(burst)])
        self.assertEqual(r["two_hour_bins"]["median"], 0)
        self.assertIsNone(r["two_hour_scatter_ppm"]["median"])
        self.assertEqual(r["adjacent_pairs"]["median"], 800)
        self.assertTrue(all(p["two_events"] == 0 for p in r["window"]["periods"]))

    def test_zero_window_and_undefined_window_have_different_denominators(self):
        tiny = curve(np.arange(10))
        short = curve(np.arange(35), name="short")
        for empty in ([], [tiny], [curve([])]):
            report = summarize(iter(empty))
            self.assertEqual(report["version"], 1)
            self.assertEqual(report["usable_sources"], 0)
            self.assertEqual(report["window"]["excluded_sources"], len(empty))
            self.assertEqual(report["valid_points"]["count"], len(empty))
            for p in report["window"]["periods"]:
                self.assertEqual(p["trials"], 0)
                self.assertIsNone(p["two_fraction"])
                self.assertIsNone(p["three_fraction"])
            json.dumps(report, allow_nan=False)
        report = summarize([short, tiny])
        self.assertEqual(report["window"]["sources"], 1)
        self.assertEqual(report["window"]["excluded_sources"], 1)
        self.assertEqual(period(report, 1)["two_fraction"], 0)
        self.assertEqual(period(report, 1)["trials"], 1024)

    def test_equal_weighting_faint_short_and_well_sampled_sources(self):
        bright = curve(np.arange(0, 1440 * 8, 12), name="bright")
        faint = curve(np.arange(12), name="faint", flux=0.1, error=0.08)
        report = summarize(iter((bright, faint)))
        self.assertEqual(period(report, 1)["two_fraction"], 0.5)
        self.assertEqual(period(report, 1)["three_fraction"], 0.5)
        self.assertEqual(period(report, 1)["trials"], 2048)
        self.assertEqual(report["two_hour_scatter_ppm"]["count"], 1)
        self.assertEqual(report["two_hour_scatter_ppm"]["median"], 0)

    def test_measured_bin_scatter_does_not_extrapolate_adjacent_differences(self):
        # The midpoints at the visit boundaries are not counted twice.
        t = np.arange(0, 601, 15)
        flux = 1000 + np.r_[np.repeat([-2, -1, 0, 1, 2], 8), 0]
        c = curve(t, flux=flux)
        r = summarize([c])
        self.assertEqual(r["two_hour_bins"]["median"], 5)
        self.assertAlmostEqual(
            r["two_hour_scatter_ppm"]["median"], 1482.6022185, places=4
        )
        self.assertEqual(r["adjacent_scatter_ppm"]["median"], 0)
        self.assertAlmostEqual(r["adjacent_spacing_minutes"]["median"], 15, places=5)
        self.assertEqual(r["median_error_ppm"]["median"], 1000)
        self.assertEqual(r["primary_points"]["median"], len(t))
        # Without the last bracketing point, there are only four complete bins.
        r = summarize([c.subset(slice(None, -1))])
        self.assertEqual(r["two_hour_bins"]["median"], 4)
        self.assertEqual(r["two_hour_scatter_ppm"]["count"], 0)
        self.assertIsNone(r["two_hour_scatter_ppm"]["median"])

    def test_noise_recovery_and_gap_qualified_adjacent_pairs(self):
        rng = np.random.default_rng(45117)
        raw = 1000 + rng.normal(size=60001)
        r = summarize([curve(np.arange(len(raw)) * 12, flux=raw)])
        self.assertAlmostEqual(r["adjacent_scatter_ppm"]["median"], 1000, delta=25)
        self.assertAlmostEqual(
            r["two_hour_scatter_ppm"]["median"], 1000 / np.sqrt(10), delta=15
        )
        self.assertEqual(r["two_hour_bins"]["median"], 6000)
        sparse = summarize([curve(np.r_[np.arange(8) * 30, np.arange(4) * 31 + 241])])
        self.assertEqual(sparse["adjacent_pairs"]["median"], 7)
        self.assertIsNone(sparse["adjacent_scatter_ppm"]["median"])

    def test_precision_restart_at_each_season_and_respect_exact_cadence(self):
        times = np.ravel(np.arange(5)[:, None] * 1440 + np.arange(5) * 30)
        raw = np.repeat(np.arange(998, 1003), 5)
        r = summarize([curve(times, flux=raw)])
        self.assertEqual(r["two_hour_bins"]["median"], 5)
        self.assertEqual(r["adjacent_pairs"]["median"], 20)
        self.assertAlmostEqual(
            r["two_hour_scatter_ppm"]["median"], 1482.6022185, places=4
        )
        # Only a zero-measure phase would exactly fit a 2 h segment.
        self.assertTrue(all(p["two_events"] == 0 for p in r["window"]["periods"]))

    def test_band_selection_deduplicates_before_counting_and_uses_best_error(self):
        mins = np.r_[np.repeat(np.arange(13), 3), np.arange(15), np.arange(15)]
        labels = np.array(["F087"] * 39 + ["F146"] * 30)
        flux = np.r_[np.ones(54) * 1000, np.arange(15)]
        errs = np.r_[np.ones(54), np.full(15, 2.0)]
        c = curve(mins, band=labels, flux=flux, error=errs)
        report = summarize([c])
        self.assertEqual(report["valid_measurements"], 69)
        self.assertEqual(report["valid_points"]["median"], 69)
        self.assertEqual(report["primary_bands"], {"F146": 1})
        self.assertEqual(report["primary_points"]["median"], 15)
        self.assertEqual(report["median_error_ppm"]["median"], 1000)
        self.assertEqual(report["adjacent_scatter_ppm"]["median"], 0)

    def test_native_quality_and_signed_difference_are_handled_separately(self):
        c = curve(np.arange(20), flux=0, name="difference")
        missing = replace(c, flux_kind="difference")
        reference = replace(
            missing,
            source=Source("reference"),
            reference_flux=np.r_[np.full(18, 1000), np.nan, np.nan],
        )
        bad = replace(c, source=Source("bad"), flux=np.full(20, np.nan))
        masked = replace(c, source=Source("masked"), quality=np.ones(20))
        zero = replace(c, source=Source("zero"))
        broken = replace(
            c, source=Source("broken"), error=np.r_[np.ones(11), np.zeros(9)]
        )
        r = summarize([missing, reference, bad, masked, zero, broken])
        self.assertEqual(r["sources"], 6)
        self.assertEqual(r["measurements"], 120)
        self.assertEqual(r["valid_measurements"], 71)
        self.assertEqual(r["valid_points"]["count"], 6)
        self.assertEqual(r["primary_points"]["median"], 18)
        self.assertEqual(r["usable_sources"], 1)
        self.assertEqual(
            r["excluded"],
            {
                "no_valid_measurements": 2,
                "missing_reference": 1,
                "invalid_baseline": 1,
                "too_few_primary_points": 1,
            },
        )
        self.assertEqual(r["adjacent_scatter_ppm"]["median"], 0)
        json.dumps(r, allow_nan=False)

    def test_bottom_hash_sample_is_order_independent_and_disclosed(self):
        curves = [curve(np.arange(40 + i * 90) * 12, name=f"s-{i}") for i in range(8)]
        curves += [curve(np.arange(8), name="short")]
        with patch.object(coverage, "_SAMPLE_LIMIT", 3):
            r = summarize(iter(curves))
            self.assertEqual(r, summarize(reversed(curves)))
        self.assertEqual(r["sampling"]["method"], "lowest_source_id_hash")
        self.assertEqual(r["sources"], 9)
        self.assertEqual(r["usable_sources"], 8)
        self.assertEqual(r["valid_measurements"], sum(len(c.time) for c in curves))
        self.assertEqual(r["valid_points"]["count"], 3)
        self.assertEqual(r["primary_points"]["count"], 3)
        self.assertEqual(r["window"]["sources"], 3)
        self.assertEqual(r["window"]["excluded_sources"], 1)
        self.assertEqual(r["window"]["unsampled_sources"], 5)
        self.assertEqual(r["sampling"]["omitted_sources"], 6)
        self.assertEqual(period(r, 1)["trials"], 3 * 1024)
        selected = sorted(curves[:-1], key=lambda x: coverage._rank(x.source_id)[0])[:3]
        self.assertEqual(
            summarize(selected)["window"]["periods"], r["window"]["periods"]
        )

    def test_bad_exposures_break_a_visit_and_never_count_as_valid(self):
        c = curve(np.arange(0, 601, 15))
        exposure = c.exposure_s.copy()
        exposure[9:12] = (0, np.nan, -1)
        report = summarize([replace(c, exposure_s=exposure)])
        self.assertEqual(report["valid_measurements"], 38)
        self.assertEqual(report["adjacent_pairs"]["median"], 36)
        self.assertEqual(report["two_hour_bins"]["median"], 4)
        self.assertIsNone(report["two_hour_scatter_ppm"]["median"])

    def test_unsupported_spans_and_unrepresentable_scatter_stay_json_safe(self):
        c = curve(np.arange(131))
        extreme = replace(c, flux=np.r_[[1e308, 1e-308] * 65, 1e-308])
        long = replace(
            c, source=Source("overspan"), time=np.r_[-1e308, np.arange(129), 1e308]
        )
        r = summarize([extreme, long])
        self.assertEqual(r["excluded"], {"unsupported_span": 1})
        self.assertEqual(r["adjacent_scatter_ppm"]["count"], 0)
        self.assertIsNone(r["adjacent_scatter_ppm"]["median"])
        json.dumps(r, allow_nan=False)

    def test_cancel_interrupts_the_generator_before_loading_the_next_source(self):
        processed = []

        def source_stream():
            for i in range(5):
                processed.append(i)
                yield curve(np.arange(50), name=str(i))

        def cancel():
            if len(processed) >= 2:
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            summarize(source_stream(), cancel=cancel)
        self.assertEqual(processed, [0, 1])
