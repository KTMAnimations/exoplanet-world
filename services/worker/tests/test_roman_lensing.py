"""Synthetic end-to-end tests in native linear flux, without external requests."""

from dataclasses import replace
import json
import unittest
from unittest.mock import patch

import numpy as np

from app.roman.lens_physics import single_excess
from app.roman.lensing import (
    LensConfig,
    fit_lens,
    lensing_series,
    model_flux,
    search_lensing,
)
from app.roman.models import LightCurve, Source


EPOCH = 2461700.5


def point(t, u0=0.3, te=1.0):
    u2 = u0**2 + (t / te) ** 2
    return (u2 + 2) / np.sqrt(u2 * (u2 + 4)) - 1


def curve(t, excess, *, noise=1.0, bands=False, seed=321):
    t = np.asarray(t)
    mask = np.arange(len(t)) % 2 == 0 if bands else np.ones(len(t), bool)
    baseline = np.where(mask, 1000.0, 420.0)
    source = np.where(mask, 500.0, 75.0)
    rng = np.random.default_rng(seed)
    return LightCurve(
        source=Source("event"),
        time=EPOCH + t,
        flux=baseline + source * excess + rng.normal(0, noise, len(t)),
        error=np.full(len(t), noise),
        quality=np.zeros(len(t), np.uint32),
        band=np.where(mask, "F146", "F087"),
        exposure_s=np.full(len(t), 52.0),
        time_system="BJD_TDB",
    )


class RomanLensingTests(unittest.TestCase):
    def detected(self, c, *, deep=False):
        out = fit_lens(c, binary=False) if deep else search_lensing(c)
        out = json.loads(json.dumps(out, allow_nan=False))
        self.assertTrue(out["signals"], out["diagnostics"].get("reason"))
        return out["signals"][0]

    def test_multiband_different_dilutions_are_achromatic(self):
        t = np.linspace(-12, 12, 600)
        c = curve(t, point(t, 0.4, 2.8), bands=True)
        m = self.detected(c)
        self.assertEqual(m["kind"], "microlensing")
        self.assertEqual(m["stage"], "peaked")
        self.assertEqual(m["achromaticity"]["status"], "consistent")
        self.assertEqual(m["single_lens"]["model"], "PSPL")
        self.assertIsNone(m["period_days"])
        self.assertIsNone(m["depth"])
        self.assertAlmostEqual(m["epoch"], EPOCH, delta=0.002)
        self.assertAlmostEqual(m["t_e_days"], 2.8, delta=0.05)
        self.assertAlmostEqual(m["u0"], 0.4, delta=0.01)
        self.assertAlmostEqual(
            m["single_lens"]["bands"]["F087"]["source_flux"], 75, delta=3
        )
        self.assertAlmostEqual(
            m["single_lens"]["bands"]["F146"]["blend_flux"], 500, delta=10
        )
        raw_snr = np.sqrt(m["delta_chi2"])
        self.assertAlmostEqual(m["snr"] * m["event_noise_scale"], raw_snr)
        replay = lensing_series(c, m)
        self.assertAlmostEqual(
            np.sum(((replay["flux"] - replay["model"]) / replay["error"]) ** 2),
            m["single_lens"]["chi2"],
            delta=0.002,
        )
        self.assertTrue(np.isnan(model_flux(m, EPOCH, "unknown")))
        self.assertGreater(float(model_flux(m, EPOCH, "F146")), 1000)
        with self.assertRaises(ValueError):
            model_flux(m, EPOCH, "F146", model="binary")
        with self.assertRaises(ValueError):
            lensing_series(replace(c, time_system="JD_UTC"), m)

    def test_chromatic_peak_and_independent_band_shapes(self):
        t = np.linspace(-5, 5, 300)
        z = point(t)
        z[1::2] = point(t[1::2] - 0.07)
        m = self.detected(curve(t, z, bands=True))
        self.assertEqual(m["achromaticity"]["status"], "inconsistent")
        self.assertGreater(m["achromaticity"]["delta_chi2"], 25)

    def test_signed_difference_flux_with_and_without_reference(self):
        t = np.linspace(-5, 5, 240)
        c = curve(t, point(t))
        raw = self.detected(c)
        diff = replace(c, flux=c.flux - 1100, flux_kind="difference")
        no_ref = self.detected(diff)
        self.assertEqual(no_ref["flux_kind"], "difference")
        b = no_ref["single_lens"]["bands"]["F146"]
        self.assertLess(b["baseline_flux"], -95)
        self.assertIsNone(b["blend_flux"])
        self.assertAlmostEqual(raw["epoch"], no_ref["epoch"], delta=1e-6)
        ref = 1080 + 20 * np.sin(t)
        loaded = replace(diff, flux=c.flux - ref, reference_flux=ref)
        restored = self.detected(loaded)
        self.assertEqual(restored["flux_kind"], "direct")
        np.testing.assert_allclose(lensing_series(loaded, restored)["flux"], c.flux)
        self.assertAlmostEqual(
            raw["single_lens"]["chi2"], restored["single_lens"]["chi2"], places=6
        )

    def test_quality_duplicates_and_insufficient_data(self):
        t = np.linspace(-5, 5, 180)
        c = curve(t, point(t))
        c.quality[0], c.flux[0], c.error[1] = 2, 1e8, 0
        c.band[2:4] = "F062"
        selected = np.r_[np.arange(len(t)), 15, 15]
        d = c.subset(selected)
        r = search_lensing(d)
        self.assertTrue(r["signals"])
        self.assertEqual(r["diagnostics"]["invalid_or_flagged"], 2)
        self.assertEqual(r["diagnostics"]["duplicate_points"], 2)
        self.assertEqual(r["diagnostics"]["omitted_bands"], {"F062": 2})
        series = lensing_series(d, r["signals"][0])
        self.assertEqual(len(series["index"]), 176)
        np.testing.assert_array_equal(series["time"], d.time[series["index"]])
        for few in (c.subset(np.arange(8)), c.subset(np.zeros(18, int)), c.subset([])):
            r = search_lensing(few)
            self.assertFalse(r["signals"])
            self.assertTrue(r["diagnostics"]["reason"])

    def test_finite_source_recovery(self):
        t = np.linspace(-5, 5, 300)
        c = curve(t, single_excess(t, 52 / 86400, 0.3, 1.0, 0.6))
        m = self.detected(c)
        self.assertEqual(m["single_lens"]["model"], "FSPL")
        self.assertAlmostEqual(m["rho"], 0.6, delta=0.03)
        self.assertAlmostEqual(m["t_e_days"], 1.0, delta=0.03)
        self.assertGreater(
            m["alternatives"]["point_source"]["chi2"], m["single_lens"]["chi2"] + 100
        )
        np.testing.assert_allclose(
            model_flux(m, c.time, c.band, c.exposure_s),
            lensing_series(c, m)["model"],
        )

    def test_short_events_and_partial_wings(self):
        for stage, t in [
            ("rising", np.linspace(-5, -0.125, 200)),
            ("falling", np.linspace(0.125, 5, 200)),
            ("peaked", np.linspace(-0.5, 0.5, 140)),
        ]:
            with self.subTest(stage=stage):
                te = 0.08 if stage == "peaked" else 1.0
                m = self.detected(curve(t, point(t, te=te)))
                self.assertEqual(m["kind"], "short_lens")
                self.assertEqual(m["stage"], stage)
                self.assertAlmostEqual(m["epoch"], EPOCH, delta=0.01)
                self.assertAlmostEqual(m["t_e_days"], te, delta=0.05)
                if stage != "peaked":
                    self.assertTrue(any("Incomplete" in flag for flag in m["flags"]))

    def test_signed_residuals(self):
        t = np.linspace(-4, 4, 401)
        for sign, label in [(1, "positive"), (-1, "negative")]:
            z = point(t) + sign * 0.04 * np.exp(-0.5 * ((t - 0.58) / 0.05) ** 2)
            m = self.detected(curve(t, z))
            a = m["anomalies"][0]
            self.assertEqual(a["sign"], label)
            self.assertGreaterEqual(a["n_points"], 3)
            self.assertAlmostEqual(a["epoch"], EPOCH + 0.58, delta=0.04)
            self.assertGreater(a["snr"], 5)
            self.assertGreater(a["leave_one_out_snr"], 2.75)

    def test_two_source_alternative_and_missing_ephemeris(self):
        t = np.linspace(-5, 5, 300)
        c = curve(t, point(t) + 0.15 * point(t - 0.5, 0.09))
        m = self.detected(c, deep=True)
        comp = m["alternatives"]
        two = comp["two_source"]
        self.assertLess(two["bic"] + 50, m["single_lens"]["bic"])
        self.assertAlmostEqual(two["epoch_2"], EPOCH + 0.5, delta=0.01)
        self.assertAlmostEqual(
            two["bands"]["F146"]["second_source_flux"], 75.0, delta=2
        )
        self.assertEqual(comp["parallax"]["status"], "unavailable")
        self.assertEqual(m["binary_lens"]["status"], "not_run")
        data = lensing_series(c, m)
        f = model_flux(m, c.time, c.band, c.exposure_s, model="two_source")
        self.assertAlmostEqual(
            np.sum(((c.flux - f) / data["error"]) ** 2), two["chi2"], delta=0.01
        )

    def test_binary_unavailable_is_explicit(self):
        t = np.linspace(-5, 5, 120)
        c = curve(t, point(t))
        with patch("app.roman.lens_binary.binary_solver", side_effect=ImportError):
            m = fit_lens(c)["signals"][0]
        self.assertEqual(m["binary_lens"]["status"], "unavailable")
        self.assertNotIn("best", m["binary_lens"])

    def test_controls_reject_noncandidates(self):
        t = np.linspace(-5, 5, 250)
        for shape, z in [
            ("constant", 0 * t),
            ("dimming", -1.0 * (np.abs(t) < 0.2)),
            ("isolated spike", 5.0 * (np.arange(len(t)) == 104)),
            ("trend", t / 10),
            ("periodic", np.cos(2 * np.pi * t / 0.8)),
            ("flare", np.exp(-np.abs(t) / np.where(t > 0, 0.21, 0.015))),
            ("smooth pulse", np.exp(-0.5 * t * t)),
        ]:
            with self.subTest(shape=shape):
                r = search_lensing(curve(t, z))
                self.assertFalse(r["signals"], shape)
                self.assertTrue(r["diagnostics"]["reason"])
                json.dumps(r, allow_nan=False)

    def test_red_noise_and_spike_guard(self):
        rng = np.random.default_rng(42)
        t = np.linspace(-5, 5, 1300)
        low = np.interp(t, t[::17], rng.normal(size=len(t[::17])))
        c = curve(t, 0.001 * low)
        c.flux[610] += 95
        c.flux[770] -= 95
        result = search_lensing(c)
        self.assertFalse(result["signals"])

    def test_invalid_parameters(self):
        c = curve(np.arange(20), np.zeros(20))
        for kw in (
            dict(min_points=3),
            dict(min_snr=float("nan")),
            dict(min_event_points=1),
        ):
            with self.assertRaises(ValueError):
                LensConfig(**kw)
        for kw in (
            dict(epoch=np.inf),
            dict(anomaly_epoch=10),
            dict(t_e_days=0),
            dict(u0=-0.1),
        ):
            with self.assertRaises(ValueError):
                fit_lens(c, **kw)


class LensVettingTests(unittest.TestCase):
    def test_offset_earlier_block_can_pin_spurious_timescale(self):
        # A true 0.09-day event, plus four badly calibrated high-weight points
        # almost a fortnight earlier. The peak is real, the inferred tE is not.
        t = np.r_[np.linspace(-14, -13.96, 4), np.linspace(-0.11, 0.11, 35)]
        c = curve(t, point(t, 0.28, 0.09), noise=2.0)
        c.flux[:4] -= 300
        c.error[:4] *= 0.06
        (signal,) = search_lensing(c)["signals"]
        vet = signal["vetting"]
        self.assertAlmostEqual(signal["epoch"], EPOCH, delta=0.01)
        self.assertEqual(signal["kind"], "microlensing")
        self.assertEqual(vet["status"], "unresolved_variability")
        self.assertTrue(vet["weak_geometry"])
        self.assertTrue(vet["poor_fit_with_weak_geometry"])
        self.assertEqual(vet["timescale_status"], "unconstrained")
        g = vet["geometry_test"]
        self.assertTrue(g["factor_three_degenerate"])
        self.assertEqual(g["local_baseline_points"], 0)
        self.assertEqual(g["separated_baseline_points"], 4)
        self.assertTrue(any("threefold" in flag for flag in signal["flags"]))

    def test_threshold_overlap_keeps_event_but_does_not_call_it_short(self):
        t = np.linspace(-5, 5, 400)
        c = curve(t, point(t, te=1.0))
        (clean,) = search_lensing(c)["signals"]
        self.assertEqual(clean["kind"], "short_lens")
        self.assertEqual(clean["vetting"]["timescale_status"], "provisional")
        limit = clean["t_e_days"] + 0.5 * clean["t_e_err_days"]
        cfg = LensConfig(short_event_days=limit)
        (event,) = search_lensing(c, config=cfg)["signals"]
        self.assertEqual(event["kind"], "microlensing")
        self.assertEqual(event["vetting"]["status"], "candidate")
        self.assertEqual(event["vetting"]["timescale_status"], "threshold_overlap")
        self.assertFalse(event["vetting"]["weak_geometry"])

    def test_short_baseline_unresolved_variability_and_correlation(self):
        t = np.linspace(-0.12, 0.09, 30)
        brightness = 0.3 * np.exp(-0.5 * (t / 0.13) ** 2)
        c = curve(t, brightness, noise=2.5)
        c = replace(
            c, extras={"aperture_flux": 0.65 * c.flux + 12, "north_arcsec": t * 0}
        )
        m = search_lensing(c)["signals"][0]
        self.assertEqual(m["kind"], "microlensing")
        vetting = m["vetting"]
        self.assertEqual(vetting["status"], "unresolved_variability")
        self.assertLess(vetting["span_over_fwhm"], 1)
        self.assertEqual(vetting["points_beyond_two_fwhm"], 0)
        self.assertIn("Unresolved", m["flags"][0])
        self.assertLess(vetting["delta_bic_vs_smooth_control"], 10)
        self.assertGreater(
            vetting["photometry_checks"]["aperture_flux"]["pearson_r"], 0.99
        )
        self.assertNotIn("north_arcsec", vetting["photometry_checks"])

    def test_prediction_scores_later_epochs_without_refitting(self):
        from app.roman.microlens_forecast import check_lens_prediction

        t = np.linspace(-4, 4, 401)
        c = curve(t, point(t))
        c = replace(
            c,
            flux=1000 + 500 * single_excess(t, 52 / 86400, 0.3, 1.0),
            metadata={"flux_unit": "nJy"},
        )
        early = c.subset(t <= -0.12)
        m = search_lensing(early)["signals"][0]
        self.assertEqual(m["stage"], "rising")
        self.assertEqual(check_lens_prediction(early, m)["status"], "no_new_data")
        correct = check_lens_prediction(c, m)
        self.assertEqual(correct["status"], "evaluated")
        later = c.time > m["baseline_end"]
        self.assertEqual(correct["points"], int(later.sum()))
        self.assertLess(correct["reduced_chi2"], 1e-5)
        self.assertGreater(correct["delta_chi2_vs_baseline"], 100)
        self.assertEqual(correct["first_epoch"], c.time[later].min())
        # Altering old data cannot improve or ruin a frozen prediction.
        changed_history = replace(c, flux=np.where(later, c.flux, c.flux * 1.4))
        self.assertEqual(check_lens_prediction(changed_history, m), correct)
        other_future = replace(c, flux=np.where(later, 1000.0, c.flux))
        missed = check_lens_prediction(other_future, m)
        self.assertLess(missed["delta_chi2_vs_baseline"], 0)
        self.assertGreater(missed["reduced_chi2"], 10)
        json.dumps(missed, allow_nan=False)

    def test_prediction_mismatches_and_sparse_updates(self):
        from app.roman.microlens_forecast import check_lens_prediction

        t = np.linspace(-4, 4, 201)
        c = curve(t, point(t))
        m = search_lensing(c.subset(t < 2))["signals"][0]
        for mismatch in (
            replace(c, source=Source("other")),
            replace(c, time_system="JD_UTC"),
            replace(c, metadata={"flux_unit": "nJy"}),
            replace(c, flux_kind="difference"),
        ):
            r = check_lens_prediction(mismatch, m)
            self.assertEqual(r["status"], "unavailable")
            self.assertTrue(r["reason"])
        old = {k: v for k, v in m.items() if k != "baseline_end"}
        self.assertEqual(check_lens_prediction(c, old)["status"], "unavailable")
        implicit = replace(c, metadata={"flux_unit": "arbitrary"})
        self.assertEqual(check_lens_prediction(implicit, m)["status"], "evaluated")
        limited = c.subset([-3, -2, -1, -1])
        limited.quality[0] = 1
        limited.band[1] = "F087"
        r = check_lens_prediction(limited, m)
        self.assertEqual(r["status"], "evaluated")
        self.assertEqual(r["points"], 1)
        self.assertEqual(r["duplicate_points"], 1)
        self.assertEqual(r["invalid_or_flagged"], 1)
        self.assertEqual(r["unknown_band_points"], 1)
        limited.quality[:] = 1
        self.assertEqual(check_lens_prediction(limited, m)["status"], "no_usable_data")
        self.assertEqual(
            check_lens_prediction(c, m, model="binary")["status"], "unavailable"
        )


class OngoingLensTests(unittest.TestCase):
    """Prefix searches using only epochs already obtained at the time of fit."""

    def test_blended_wings_across_pairs_of_exposures(self):
        # There is never a contiguous run of three bright exposures at
        # the within-visit cadence. The other 95% of the flux is blended.
        visits = np.arange(-6.0, 0, 0.1) - 0.6
        times = np.sort(np.r_[visits, visits + 0.001])
        for stage, t in (("rising", times), ("falling", -times[::-1])):
            with self.subTest(stage=stage):
                c = curve(t, 0.1 * point(t, 0.4, 2), noise=2.0, seed=13)
                result = search_lensing(c)
                meta = result["diagnostics"]["visit_trigger"]
                self.assertTrue(meta["visit_only"])
                self.assertEqual(meta["total_visits"], len(visits))
                self.assertGreaterEqual(meta["supported_visits"], 3)
                self.assertEqual(meta["edge"], stage)
                m = result["signals"][0]
                self.assertEqual(m["stage"], stage)
                self.assertEqual(m["kind"], "microlensing")
                self.assertEqual(m["vetting"]["status"], "unresolved_variability")
                self.assertTrue(any("Incomplete peak" in f for f in m["flags"]))
                # All raw measurements contribute to the fit.
                self.assertEqual(len(lensing_series(c, m)["time"]), len(t))

    def test_last_visit_alone_cannot_launch_a_trigger(self):
        visits = np.arange(-6.0, 0, 0.1)
        t = np.sort(np.r_[visits, visits + 0.001])
        c = curve(t, np.zeros_like(t), seed=13)
        c.flux[-2:] += 300
        self.assertFalse(search_lensing(c)["signals"])

    def test_correlated_defects_in_two_visits_do_not_suffice(self):
        visits = np.arange(-6.0, 0, 0.1)
        t = np.sort(np.r_[visits, visits + 0.001])
        for bad, seed, jitter in ((1, 2, 1.8), (2, 10, 0.95), (2, 4, 3.0)):
            with self.subTest(bad=bad, seed=seed):
                # Both exposures experience the same visit-dependent offset.
                offsets = np.random.default_rng(500 + seed).normal(size=len(visits))
                c = curve(t, 0.004 * jitter * offsets.repeat(2), noise=2, seed=seed)
                c.flux[-2 * bad :] += 30
                r = search_lensing(c)
                self.assertFalse(r["signals"])
                meta = r["diagnostics"]["visit_trigger"]
                self.assertTrue(meta["visit_only"])
                self.assertGreater(meta["noise_scale"], 1)
                self.assertLess(meta["leave_two_visits_out_delta_chi2"], 16)

    def test_controls_reject_one_sided_changes(self):
        t = np.linspace(-6, 0, 240)
        x = 1 + t / 6
        for control, shape in (
            ("linear", x),
            ("quadratic", (x - 0.2) ** 2),
            ("dimming", -np.exp(-0.5 * ((x - 0.2) / 0.2) ** 2)),
            ("step", x > 0.8),
            ("flare", np.exp(-abs(t + 0.4) / np.where(t < -0.4, 0.35, 1.4))),
        ):
            with self.subTest(control=control):
                c = curve(t, 0.48 * shape, noise=12.0, seed=13)
                result = search_lensing(c)
                self.assertFalse(result["signals"])
                d = result["diagnostics"]
                self.assertEqual(d["alternative"], control)
                self.assertNotIn("prior_rise", d)
                if control == "quadratic":
                    self.assertAlmostEqual(
                        d["alternatives"][control]["trough_epoch"],
                        EPOCH - 4.8,
                        delta=0.2,
                    )
                if control == "dimming":
                    model = model_flux(d, c.time, c.band, model=control)
                    self.assertLess(np.std(model - c.flux), 15)

    def test_sparse_trough_is_explicitly_ambiguous(self):
        t = np.linspace(-0.21, 0, 28)
        x = (t - t.min()) / np.ptp(t)
        c = curve(t, (x - 0.2) ** 2, noise=20, seed=10)
        signal = search_lensing(c)["signals"][0]
        self.assertTrue(signal["vetting"]["competitive_trough"])
        self.assertEqual(signal["vetting"]["status"], "unresolved_variability")
        self.assertTrue(any("brightness minimum" in f for f in signal["flags"]))

    def test_poor_flare_fit_preserves_an_earlier_rise_for_review_only(self):
        t = np.linspace(-12, -0.6, 360)
        rise = 0.4 * point(t, 0.4, 2)
        transient = 0.24 * np.exp(-abs(t + 1.5) / np.where(t < -1.5, 0.08, 0.3))
        c = curve(t, rise + transient, seed=13)
        r = search_lensing(c)
        m = r["signals"][0]
        v = m["vetting"]
        self.assertEqual(v["status"], "unresolved_variability")
        self.assertIn("flare fits better", m["flags"][1])
        self.assertGreater(m["alternatives"]["flare"]["reduced_chi2"], 3)
        prior = v["prior_rise"]
        self.assertLess(prior["last_epoch"], prior["cutoff"])
        self.assertGreater(prior["flare_delta_bic"], 10)
        prefix = search_lensing(c.subset(c.time < prior["cutoff"]))
        self.assertEqual(prefix["signals"][0]["stage"], "rising")
        self.assertEqual(prefix["signals"][0]["vetting"]["status"], "partial")
        self.assertEqual(prefix["diagnostics"]["used_points"], prior["points"])
        json.dumps(r, allow_nan=False)
