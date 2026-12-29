"""Exercise the published models, owner-scoped evidence and the portable replay."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from app.roman.files import load_curve
from app.roman.ingest_table import iter_curves
from app.roman.lensing import search_lensing
from app.roman.models import LightCurve, Source
from app.roman.reports import (
    evidence_zip,
    plot_kinds,
    render_plot,
    report_markdown,
    write_evidence,
)
from app.roman.transit import TransitConfig, check_predictions, search_transits


def observations(family="transit"):
    """One corrupted row and one other band exercise the analysis masks."""
    rng = np.random.default_rng(4072)
    time = np.arange(0.0, 12.0, 0.0095)
    delta = time - 4.873
    quality = np.zeros(len(time), dtype="uint32")
    quality[0] = 512
    error = np.full(len(time), 0.00097)
    flux = 1 + rng.normal(0, error)
    band = np.repeat("F146", len(time))
    if family == "transit":
        phase = (delta + 1.086) % 2.172 - 1.086
        flux -= 0.009 * np.clip((0.062 - np.abs(phase)) / 0.012, 0.0, 1.0)
    elif family == "lens":
        u = np.sqrt(0.36**2 + (delta / 0.8) ** 2)
        flux += 0.6 * ((u**2 + 2) / (u * np.sqrt(u**2 + 4)) - 1)
        flux += 0.01 * np.exp(-0.5 * ((delta - 0.125) / 0.02) ** 2)
        band[::4] = "F087"
        flux[::4] *= 0.75
    flux[0] = np.nan
    return LightCurve(
        Source("Roman-001", 267.982, -24.012, {"mass_solar": 1.0, "radius_solar": 1.0}),
        time + 2461723.0,
        flux,
        error,
        band,
        np.full(len(time), 47.5),
        quality,
        "BJD_TDB",
        metadata={"synthetic": True, "flux_unit": "relative"},
        exposure_id=[f"exp-{i:05d}" for i in range(len(time))],
        extras={"centroid_dx": rng.normal(0, 0.01, len(time)), "../../opaque": time},
    )


def stamps():
    xy = np.arange(-5, 6)
    profile = np.exp(-0.5 * (xy[:, None] ** 2 + xy[None, :] ** 2) / 0.78**2)
    return {
        "reference": profile,
        "difference": 0.01 * profile,
        "error": np.full(profile.shape, 0.001),
    }


def unzip(data):
    return zipfile.ZipFile(io.BytesIO(data))


def historic():
    """Fake epochs include rejected, duplicate and different-filter observations."""
    period = 0.2701
    rows = []
    for j in range(96):
        t = 56000.125 + j // 2 + (j % 2) * 0.01
        rows.append(
            {
                "sourceid": "2701",
                "catid": str(j),
                "mjdobs": t,
                "filter": "Ks",
                "phot_flag": 0,
                "ambiguous_match": 0,
                "mag": float(16 + 0.1 * np.cos(2 * np.pi * t / period)),
                "emag": 0.08,
            }
        )
    row = rows[0]
    rows.extend(
        [
            row,
            {**row, "catid": "other", "filter": "Y"},
            {**row, "catid": "bad", "phot_flag": 1},
            {**row, "catid": "unclear", "ambiguous_match": 1},
            {**row, "catid": "noerr", "emag": None},
        ]
    )
    return {
        "status": "periodic_lead",
        "association": "ambiguous",
        "source_id": "2701",
        "snapshot": {"rows": rows, "retrieved_at": "2026-12-27T00:00:00Z"},
        "samples": 96,
        "groups": 48,
        "period_days": period,
        "period_hours": period * 24,
        "start_mjd": 56000.125,
        "end_mjd": 56047.135,
        "checked_at": "2026-12-28T02:43:00Z",
        "flags": ["Independent source identification required."],
        "known_period_matches": [
            {
                "name": "TEST-BINARY",
                "classification": "eclipsing_binary",
                "catalog_period_days": 2 * period,
                "relation": "half_period",
                "delta_seconds": 0,
                "separation_arcsec": 0.15,
                "catalog": "test",
            }
        ],
        "peaks": [{"period_hours": period * 24, "power": 0.25}],
        "aliases": [
            {"kind": "double_period", "period_hours": 2 * period * 24, "power": 0.08}
        ],
    }


class RomanReports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.curve = observations()
        result = search_transits(
            cls.curve, config=TransitConfig(max_signals=1, physical_fit=False)
        )
        cls.signal = result["signals"][0]
        cls.context = {
            "run_id": "123",
            "version": "test",
            "revision": 2,
            "program": 1054,
            "data_kind": "science",
            "config": {
                "max_period_days": 10,
                "token": "OMIT",
                "light_curve_csv": "OMIT",
            },
            "diagnostics": result["diagnostics"],
            "calibration": {
                "status": "measured",
                "statistic": "test statistic",
                "trials": 99,
                "exceedances": 1,
                "p_value": 0.02,
                "resolution": 0.01,
                "ci95": [0.0002, 0.053],
                "limitations": ["Selected period range only."],
            },
            "private": "OMIT",
            "localization": {
                "status": "consistent",
                "dx_px": 0.12,
                "dy_px": 0.15,
                "offset_px": 0.19,
            },
            "catalogs": {
                "status": "possible_match",
                "matches": [
                    {
                        "name": "CLOSER",
                        "classification": "eclipsing_binary",
                        "period_days": 2.6,
                        "separation_arcsec": 0.01,
                        "epoch": 2354990.0,
                        "time_system": "JD_UTC",
                    }
                ],
                "coverage": "partial",
                "snapshots": [
                    {"catalog": "LOCAL", "rows": [{"name": "retained-only-in-data"}]}
                ],
                "checks": [{"catalog": "LOCAL", "rows": 1}],
            },
            "historical": historic(),
            "assessment": {
                "disposition": "counterpart",
                "reasons": ["Inspect possible contamination."],
                "next_steps": ["Measure the companion independently."],
                "applied_checks": ["Comparison stars"],
            },
            "field_vetting": {
                "status": "review",
                "band": "F146",
                "time_system": "BJD_TDB",
                "flags": ["A coincident signal requires review."],
                "limitations": ["Reference noise may be correlated."],
                "shared_exposures": {
                    "status": "review",
                    "reference_stars": 8,
                    "events": [
                        {
                            "epoch": float(cls.signal["epoch"]),
                            "role": "event",
                            "sign": "negative",
                            "window": {
                                "agreement_fraction": 0.875,
                                "median_directional_residual": 2.4,
                                "review": True,
                            },
                            "target_peak": {
                                "review": False,
                                "time": float(cls.signal["epoch"]) + 0.001,
                            },
                        }
                    ],
                },
                "ephemerides": {
                    "status": "review",
                    "nearby_count": 1,
                    "matches": [
                        {
                            "source_id": "Nearby-002",
                            "period_ratio": [1, 2],
                            "relation": "period_alias",
                            "separation_arcsec": 0.01,
                            "nearby": True,
                            "shared_events": 2,
                            "shared_exposures": 4,
                        }
                    ],
                },
            },
            "provenance": {
                "sha256": "f" * 64,
                "path": "/user/private",
                "url": "https://example.com/obs?api_key=OMIT",
            },
            "review": {
                "decision": "uncertain",
                "note": "<script>alert('unsafe')</script>",
            },
            "follow_up": {"flags": ["Timing unresolved."], "status": "not_evaluated"},
        }
        cls.bundle = evidence_zip(
            cls.curve, cls.signal, context=cls.context, stamps=stamps()
        )

    def assert_png(self, content):
        with Image.open(io.BytesIO(content)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertGreaterEqual(image.width, 1200)
            self.assertGreaterEqual(image.height, 670)
            low, high = image.convert("L").getextrema()
            self.assertLess(low, 100)
            self.assertEqual(high, 255)

    def test_bundle_includes_complete_portable_records(self):
        with unzip(self.bundle) as archive:
            names = set(archive.namelist())
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(names - {"manifest.json"}, set(manifest["files"]))
            self.assertEqual(len(names), len(archive.namelist()))
            for name, item in manifest["files"].items():
                self.assertEqual(name, Path(name).name)
                buf = archive.read(name)
                self.assertEqual(item["bytes"], len(buf))
                self.assertEqual(item["sha256"], hashlib.sha256(buf).hexdigest())
                if name.endswith(".png"):
                    self.assert_png(buf)
            self.assertEqual(
                archive.read("LICENSE"),
                (Path(__file__).resolve().parents[3] / "LICENSE").read_bytes(),
            )
            self.assertTrue(
                {
                    "overview.png",
                    "events.png",
                    "pixels.png",
                    "checks.csv",
                    "events.csv",
                    "predictions.csv",
                }
                <= names
            )
            meta = json.loads(archive.read("metadata.json"))
            self.assertEqual(meta["data_kind"], "synthetic")
            self.assertEqual(meta["context"]["config"], {"max_period_days": 10})
            self.assertEqual(
                meta["context"]["provenance"],
                {"sha256": "f" * 64, "url": "https://example.com/obs"},
            )
            self.assertEqual(meta["context"]["catalogs"], self.context["catalogs"])
            self.assertNotIn("OMIT", str(meta))
            self.assertEqual(meta["signal"], self.signal)
            self.assertNotIn(
                "retained-only-in-data", archive.read("report.md").decode()
            )
            self.assertNotIn("<script>", archive.read("report.md").decode())
            self.assertIn("Timing unresolved.", archive.read("report.md").decode())
            self.assertIn("Conditional p-value", archive.read("report.md").decode())
            self.assertIn(
                "Selected period range only.", archive.read("report.md").decode()
            )
            for name in ("report.md", "submission-draft.md"):
                self.assertIn("Synthetic or injected", archive.read(name).decode())
            with np.load(
                io.BytesIO(archive.read("pixels.npz")), allow_pickle=False
            ) as images:
                np.testing.assert_array_equal(
                    images["difference"], stamps()["difference"]
                )
            with np.load(
                io.BytesIO(archive.read("curve.npz")), allow_pickle=False
            ) as raw:
                np.testing.assert_array_equal(raw["quality"], self.curve.quality)
                np.testing.assert_array_equal(raw["valid"], self.curve.valid)
                np.testing.assert_array_equal(raw["flux"], self.curve.flux)
                for field, original in meta["extra_columns"].items():
                    np.testing.assert_array_equal(
                        raw[field], self.curve.extras[original]
                    )
            with np.load(
                io.BytesIO(archive.read("analysis.npz")), allow_pickle=False
            ) as fit:
                i = fit["index"]
                self.assertNotIn(0, i)
                np.testing.assert_array_equal(fit["time"], self.curve.time[i])
                np.testing.assert_allclose(
                    fit["flux"] * fit["trend"], self.curve.flux[i]
                )
                np.testing.assert_allclose(
                    fit["residual_sigma"], (fit["flux"] - fit["model"]) / fit["error"]
                )
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "input.csv"
                path.write_bytes(archive.read("input.csv"))
                [again] = list(iter_curves(path))
                np.testing.assert_array_equal(again.flux, self.curve.flux)
                np.testing.assert_array_equal(again.time, self.curve.time)
                np.testing.assert_array_equal(again.exposure_id, self.curve.exposure_id)

    def test_offline_replay_detects_changed_file(self):
        with tempfile.TemporaryDirectory() as folder, unzip(self.bundle) as archive:
            archive.extractall(folder)

            def invoke(*args):
                return subprocess.run(
                    [sys.executable, "replay.py", *args],
                    cwd=folder,
                    capture_output=True,
                    timeout=60,
                    text=True,
                )

            replay = invoke("--dpi", "150")
            self.assertEqual(replay.returncode, 0, replay.stderr)
            for name in ("overview.png", "events.png", "pixels.png", "history.png"):
                rendered = Path(folder) / "replayed" / name
                self.assert_png(rendered.read_bytes())
                with Image.open(rendered) as img:
                    self.assertEqual(img.width, 1800)
            (Path(folder) / "input.csv").write_text("changed")
            failed = invoke("--verify-only")
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("input.csv", failed.stderr)

    def test_history_shares_the_quality_mask_and_uses_only_native_epochs(self):
        h = self.context["historical"]
        self.assertIn("history", plot_kinds(self.signal, historical=h))
        with unzip(self.bundle) as archive:
            meta = json.loads(archive.read("metadata.json"))
            self.assertEqual(meta["context"]["historical"], h)
            self.assertEqual(meta["history_plot"]["comparison"]["name"], "TEST-BINARY")
            self.assertEqual(meta["history_plot"]["origin_mjd"], 56000.125)
            expected = np.array([row["mjdobs"] for row in h["snapshot"]["rows"][:96]])
            with np.load(
                io.BytesIO(archive.read("history.npz")), allow_pickle=False
            ) as data:
                np.testing.assert_array_equal(data["time_mjd"], expected)
                np.testing.assert_allclose(
                    data["grouped_time_mjd"], expected.reshape(-1, 2).mean(axis=1)
                )
                for key, p in (("measured_phase", 0.2701), ("binary_phase", 0.5402)):
                    np.testing.assert_allclose(
                        data[key], ((expected - expected[0]) % p) / p
                    )
            for path, n in (
                ("history.csv", 96),
                ("history-groups.csv", 48),
                ("history-known_period_matches.csv", 1),
            ):
                self.assertEqual(
                    len(list(csv.DictReader(io.StringIO(archive.read(path).decode())))),
                    n,
                )
            # Changing the target's ephemeris must never shift a VIRAC2 phase.
            revised = {**self.signal, "epoch": 2464000.12, "period_days": 3.19}
            same = render_plot(
                self.curve, revised, context=self.context, kind="history"
            )
            self.assertEqual(archive.read("history.png"), same)

    def test_counterparts_assessment_and_field_flags_in_evidence(self):
        with unzip(self.bundle) as archive:
            self.assertIn(
                "Candidate counterpart review",
                archive.read("submission-draft.md").decode().splitlines()[0],
            )
            for file in ("report.md", "submission-draft.md"):
                document = archive.read(file).decode()
                self.assertIn("half the published period", document)
                self.assertIn("TEST-BINARY", document)
                self.assertIn("Inspect possible contamination.", document)
                self.assertIn("Measure the companion independently.", document)
                self.assertIn("Comparison stars", document)
            report = archive.read("report.md").decode()
            for phrase in (
                "No phase or epoch is transferred",
                "MJD 56000.125",
                "2026-12-27",
                "A coincident signal requires review.",
                "Reference noise may be correlated.",
                "Nearby-002",
                "Peak exposure",
                "double_period",
            ):
                self.assertIn(phrase, report)
            self.assertIn(
                "window_agreement_fraction",
                archive.read("field-exposures.csv").decode(),
            )
            self.assertIn("Nearby-002", archive.read("field-ephemerides.csv").decode())

    def test_missing_or_inconsistent_history_never_fabricates_samples(self):
        h = historic()
        for record in (
            None,
            {},
            {"samples": 4},
            {**h, "samples": 1000},
            {**h, "snapshot": {**h["snapshot"], "truncated": True}},
            {**h, "snapshot": {"rows": [{"sourceid": "wrong"}]}},
        ):
            self.assertNotIn("history", plot_kinds(self.signal, historical=record))
        with self.assertRaisesRegex(ValueError, "historical"):
            render_plot(
                self.curve,
                self.signal,
                kind="history",
                context={"historical": {"status": "missing"}},
            )
        # An unmeasured period still allows a chronological plot when rows pass the filters.
        bare = {**h, "period_days": None, "known_period_matches": None}
        self.assert_png(
            render_plot(
                self.curve, self.signal, kind="history", context={"historical": bare}
            )
        )
        limited = report_markdown(
            self.curve,
            self.signal,
            context={
                "historical": {
                    "status": "insufficient_data",
                    "flags": ["No verified epochs."],
                },
                "field_vetting": {
                    "status": "insufficient_data",
                    "shared_exposures": {"reason": "No common baseline."},
                },
                "assessment": {"disposition": "inconclusive"},
            },
        )
        self.assertIn("No verified epochs.", limited)
        self.assertIn("No common baseline.", limited)

    def test_unmatched_binary_fold_is_only_a_comparison(self):
        h = {**historic(), "known_period_matches": []}
        eligible = {
            "name": "NEAR",
            "period_days": 0.51,
            "classification": "eclipsing_binary",
            "separation_arcsec": 0.42,
        }
        catalogs = {
            "matches": [
                {
                    **eligible,
                    "name": "OTHER",
                    "classification": "pulsator",
                    "separation_arcsec": 0.01,
                },
                {
                    **eligible,
                    "name": "INVALID",
                    "period_days": None,
                    "separation_arcsec": 0.02,
                },
                {**eligible, "name": "FAR", "separation_arcsec": 0.83},
                eligible,
            ]
        }
        with unzip(
            evidence_zip(self.curve, context={"historical": h, "catalogs": catalogs})
        ) as archive:
            spec = json.loads(archive.read("metadata.json"))["history_plot"]
            self.assertFalse(spec["comparison"]["period_match"])
            self.assertEqual(spec["comparison"]["name"], "NEAR")
            self.assertNotIn("history-known_period_matches.csv", archive.namelist())

    def test_sky_map_uses_comparison_positions_and_relative_image_offset(self):
        from app.roman.finding_chart import prepare

        context = {
            "catalogs": {
                "target": {
                    "ra_deg": 359.99999,
                    "dec_deg": 60.0,
                    "comparison_jyear": 2026.7,
                },
                "neighbors": [
                    {
                        "name": "A",
                        "catalog": "VIRAC2",
                        "ra_deg": 20.0,
                        "at_ra_deg": 0.00001,
                        "at_dec_deg": 60.0,
                    },
                    {
                        "name": "invalid",
                        "catalog": "No position",
                        "at_ra_deg": 363.0,
                        "at_dec_deg": 60.0,
                    },
                ],
                "matches": [
                    {
                        "name": "prior",
                        "catalog": "test",
                        "at_ra_deg": 359.99999,
                        "at_dec_deg": 60.0001,
                    }
                ],
            },
            "localization": {
                "status": "unresolved",
                "variation": {
                    "status": "consistent",
                    "sky": {
                        "east_arcsec": 0.01,
                        "north_arcsec": -0.015,
                        "relative_error_arcsec": 0.01,
                    },
                },
            },
        }
        points = prepare(context)["points"]
        self.assertEqual(
            [p["role"] for p in points], ["report", "neighbor", "variation"]
        )
        self.assertAlmostEqual(points[0]["north_arcsec"], 0.36, places=6)
        self.assertAlmostEqual(points[1]["east_arcsec"], 0.036, places=6)
        self.assertEqual(points[2]["north_arcsec"], -0.015)
        self.assertNotIn("field", plot_kinds(None, catalogs={"target": {}}))
        self.assertIn("field", plot_kinds(None, catalogs=context["catalogs"]))
        standalone = render_plot(self.curve, self.signal, kind="field", context=context)
        with unzip(evidence_zip(self.curve, self.signal, context=context)) as archive:
            self.assertEqual(standalone, archive.read("field.png"))
            self.assertEqual(
                json.loads(archive.read("metadata.json"))["sky_map"]["points"], points
            )
            self.assertEqual(len(archive.read("field.csv").splitlines()), 4)
        context["localization"]["variation"]["status"] = "unresolved"
        self.assertEqual(len(prepare(context)["points"]), 2)
        with self.assertRaisesRegex(ValueError, "No catalog positions"):
            render_plot(self.curve, self.signal, kind="field", context={})

    def test_partial_variation_figures_preserve_unresolved_event(self):
        from app.roman.assessment import assess

        curve = observations("lens")
        signal = search_lensing(curve)["signals"][0]
        signal["vetting"]["status"] = "unresolved_variability"
        loc = {
            "status": "unresolved",
            "stamp_kind": "variation",
            "variation": {
                "status": "consistent",
                "offset_px": 0.1,
                "offset_error_px": 0.11,
                "snr": 8.5,
                "pair_count": 5,
                "flagged_cores": 10,
                "diagnostics": {
                    "unmasked_peak_pairs": 2,
                    "without_peak_pixel": {"offset_px": 0.089, "status": "consistent"},
                    "leave_one_pair_out": {"tested": 5, "same_status": 4},
                },
                "warnings": ["Check masked pixels."],
            },
        }
        ctx = {
            "program": 1054,
            "localization": loc,
            "paired_photometry": {
                "status": "inconclusive",
                "metrics": {
                    "lens_shape": {
                        "geometry_tension": True,
                        "max_unblended_fractional_change": 0.000125,
                        "image": {
                            "fractional_change": 0.251,
                            "error": 0.011,
                            "snr": 22.8,
                        },
                    }
                },
            },
        }
        assessment = assess(signal, ctx)
        self.assertEqual(assessment["disposition"], "inconclusive")
        self.assertIn("nonnegative blending", " ".join(assessment["reasons"]))
        with unzip(evidence_zip(curve, signal, context=ctx, stamps=stamps())) as bundle:
            report = bundle.read("report.md").decode()
            self.assertIn("Unresolved brightness variation", report.splitlines()[0])
            self.assertIn("Einstein time unconstrained", report)
            self.assertIn("Trial Einstein time", report)
            self.assertIn("Baseline points in the peak window", report)
            self.assertIn("one-third or three times", report)
            draft_text = bundle.read("submission-draft.md").decode()
            self.assertIn("Einstein time and lens mass remain undetermined", draft_text)
            self.assertNotIn("has an Einstein timescale of", draft_text)
            self.assertIn(
                "Unresolved brightness variation",
                bundle.read("submission-draft.md").decode().splitlines()[0],
            )
            self.assertIn("Pairs with usable peak pixel | 2", report)
            self.assertIn("Offset without peak pixel (px) | 0.089", report)
            self.assertIn("Pair omissions retaining the classification | 4", report)
            self.assertIn("Partial brightness change", report)
            self.assertIn("Check masked pixels.", report)
            self.assertIn("at most 125 ppm", report)
            self.assertEqual(
                json.loads(bundle.read("metadata.json"))["context"]["localization"][
                    "status"
                ],
                "unresolved",
            )
            self.assert_png(bundle.read("pixels.png"))
        loc["variation"]["status"] = "off_target"
        self.assertEqual(assess(signal, ctx)["disposition"], "check_field")

    def test_ogle_evidence_keeps_derived_records_and_replays_exactly(self):
        sample = self.curve.subset(slice(1, 13))
        record = {
            "status": "compared",
            "name": "OGLE-BLG-ECL-000001",
            "band": "F146",
            "ogle_band": "I",
            "catalog_sha256": "a" * 64,
            "sha256": "b" * 64,
            "visits": 4,
            "observations": 12,
            "selected_model": "recent_linear",
            "period_days": 1.01234567,
            "epoch_hjd": 2457000.42,
            "quadratic_omitted_rms_fraction": 0.02,
            "limitations": ["Check optical timing."],
            "seasons": [
                {"year": 2022, "offset_minutes": -3.2},
                {"year": 2024, "offset_minutes": -5.2},
            ],
            "backtests": [
                {
                    "year": 2024,
                    "last_training_year": 2022,
                    "absolute_error_minutes": {"catalog": 5.2, "recent_linear": 0.3},
                }
            ],
            "models": [
                {
                    "method": "recent_linear",
                    "scale": 0.9,
                    "intercept": 0.1,
                    "omitted_visit_rms_fraction": 0.035,
                    "pearson": 0.89,
                }
            ],
            "samples": [
                {
                    "time": t,
                    "observed": f,
                    "error": e,
                    "predicted": 0.9 * f + 0.1,
                    "catalog_prediction": 1.0,
                    "visit": str(i // 3),
                    "exposure_s": 47.5,
                }
                for i, (t, f, e) in enumerate(
                    zip(sample.time, sample.flux, sample.error)
                )
            ],
        }
        ctx = {
            "ogle": {**record, "raw_optical_rows": [{"hjd": 2457013.0, "mag": 15.7}]}
        }
        self.assertIn("ogle", plot_kinds(self.signal, ogle=record))
        with (
            tempfile.TemporaryDirectory() as folder,
            unzip(evidence_zip(self.curve, self.signal, context=ctx)) as z,
        ):
            self.assertEqual(
                json.loads(z.read("metadata.json"))["context"]["ogle"], record
            )
            for suffix in ("samples", "models", "seasons", "backtests"):
                self.assertIn(f"ogle-{suffix}.csv", z.namelist())
            held_out = next(
                csv.DictReader(z.read("ogle-backtests.csv").decode().splitlines())
            )
            self.assertEqual(float(held_out["recent_linear_error_minutes"]), 0.3)
            self.assertIn("1.01234567", z.read("report.md").decode())
            for name in ("report.md", "submission-draft.md"):
                text = z.read(name).decode()
                for phrase in (
                    "Soszyński et al.",
                    "saved VizieR",
                    "source of the variation remains uncertain",
                    "3.5%",
                    "2%",
                ):
                    self.assertIn(phrase, text)
            self.assertIn("Check optical timing.", z.read("report.md").decode())
            from matplotlib import rcParams, style

            with style.context("ggplot"):
                active = rcParams["axes.facecolor"]
                self.assertEqual(
                    render_plot(self.curve, self.signal, kind="ogle", context=ctx),
                    z.read("ogle.png"),
                )
                self.assertEqual(rcParams["axes.facecolor"], active)
            z.extractall(folder)
            subprocess.run(
                [sys.executable, "replay.py"],
                cwd=folder,
                check=True,
                capture_output=True,
                timeout=60,
            )
            self.assertEqual(
                (Path(folder) / "replayed" / "ogle.png").read_bytes(),
                z.read("ogle.png"),
            )
        catalog_only = {
            "status": "compared",
            "selected_model": "catalog",
            "samples": [
                {**row, "predicted": row["catalog_prediction"]}
                for row in record["samples"]
            ],
        }
        self.assert_png(
            render_plot(
                self.curve, self.signal, kind="ogle", context={"ogle": catalog_only}
            )
        )
        self.assertIn(
            "No held-out Roman visit score",
            report_markdown(self.curve, self.signal, context={"ogle": catalog_only}),
        )

    def test_ogle_insufficient_data_keeps_reason_without_plot(self):
        record = {
            "status": "insufficient",
            "reason": "Too few earlier seasons.",
            "selected_model": None,
        }
        self.assertNotIn("ogle", plot_kinds(self.signal, ogle=record))
        with unzip(
            evidence_zip(self.curve, self.signal, context={"ogle": record})
        ) as z:
            self.assertNotIn("ogle.png", z.namelist())
            self.assertNotIn("ogle-samples.csv", z.namelist())
            for name in ("report.md", "submission-draft.md"):
                self.assertIn(record["reason"], z.read(name).decode())
        with self.assertRaisesRegex(ValueError, "OGLE-IV"):
            render_plot(self.curve, self.signal, kind="ogle", context={"ogle": record})

    def test_paired_photometry_and_revision_provenance(self):
        curve = replace(self.curve, metadata={"flux_unit": "relative"})
        pair = {
            "status": "discrepant",
            "reason": "Different directions.",
            "flags": ["Inspect both extractions."],
            "shared_count": 23,
            "paired_count": 16,
            "in_count": 4,
            "baseline_count": 12,
            "catalog_depth": 0.002,
            "image_depth": -0.0015,
            "catalog_snr": 6.5,
            "image_snr": -4.1,
            "metrics": {"excluded": 7},
            "provenance": {"revision": 2},
        }
        context = {
            "program": 1054,
            "paired_photometry": pair,
            "follow_up": {"new_revision": 2, "status": "inconclusive"},
        }
        with unzip(
            evidence_zip(curve, self.signal, context=context, follow_curve=curve)
        ) as archive:
            record = json.loads(archive.read("metadata.json"))
            self.assertEqual(record["context"]["paired_photometry"], pair)
            self.assertEqual(record["follow_curve"]["data_kind"], "commissioning")
            report = archive.read("report.md").decode()
            for phrase in (
                "discrepant",
                "reuse photons",
                "Different directions.",
                "Inspect both extractions.",
                "23 | 16 | 4 | 12",
                "Catalog | 2000 | 6.5",
                "Image | -1500 | -4.1",
            ):
                self.assertIn(phrase, report)
        limited = report_markdown(
            curve,
            self.signal,
            context={
                "paired_photometry": {"status": "inconclusive", "baseline_count": 0}
            },
        )
        self.assertIn("No matched baseline", limited)

    def test_uploaded_follow_up_keeps_its_own_measurements_and_repeats_frozen_test(
        self,
    ):
        later = replace(
            self.curve,
            time=self.curve.time + 6 * 2.172,
            flux=self.curve.flux
            + np.random.default_rng(20).normal(0, 0.0003, len(self.curve.time)),
            exposure_id=None,
            metadata={
                "synthetic": True,
                "flux_unit": "normalized",
                "source_tag": "later",
            },
        )
        outcome = check_predictions(later, self.signal)
        self.assertEqual(outcome["status"], "measured")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            context = {"follow_up": {**outcome, "sha256": "a" * 64}}
            bundle = write_evidence(
                root / "evidence.zip",
                self.curve,
                self.signal,
                context=context,
                follow_curve=later,
            )
            with zipfile.ZipFile(bundle) as archive:
                self.assertIn("follow_up_events.csv", archive.namelist())
                self.assertIn("follow-up.csv", archive.namelist())
                archive.extractall(root)
            raw = load_curve(root / "curve.npz")
            new = load_curve(root / "follow-up.npz")
            np.testing.assert_array_equal(raw.time, self.curve.time)
            np.testing.assert_array_equal(
                raw.extras["../../opaque"], self.curve.extras["../../opaque"]
            )
            np.testing.assert_array_equal(new.time, later.time)
            self.assertEqual(new.metadata["source_tag"], "later")
            self.assertIsNone(new.exposure_id)
            meta = json.loads((root / "metadata.json").read_bytes())
            self.assertEqual(meta["follow_curve"]["data_kind"], "synthetic")
            self.assertEqual(meta["context"]["follow_up"]["sha256"], "a" * 64)
            self.assertEqual(check_predictions(new, meta["signal"]), outcome)
        with self.assertRaisesRegex(ValueError, "original source"):
            evidence_zip(
                self.curve,
                self.signal,
                follow_curve=replace(later, source=Source("another")),
            )

    def test_lensing_fit_and_difference_units(self):
        original = observations("lens")
        reference = np.where(original.band == "F146", 1.0, 0.75)
        curve = replace(
            original,
            flux=original.flux - reference,
            flux_kind="difference",
            reference_flux=reference,
        )
        signal = search_lensing(curve)["signals"][0]
        self.assertEqual(plot_kinds(signal), ["overview", "residuals"])
        with unzip(evidence_zip(curve, signal)) as archive:
            self.assert_png(archive.read("residuals.png"))
            report = archive.read("report.md").decode()
            self.assertIn("Timescale alone", report)
            self.assertIn("Achromaticity", report)
            self.assertNotIn("predictions.csv", archive.namelist())
            with np.load(
                io.BytesIO(archive.read("analysis.npz")), allow_pickle=False
            ) as fitted:
                np.testing.assert_allclose(
                    fitted["flux"], original.flux[fitted["index"]]
                )
                self.assertTrue(np.isfinite(fitted["model"]).all())
                self.assertEqual(set(fitted["band"]), {"F146", "F087"})
            with np.load(
                io.BytesIO(archive.read("curve.npz")), allow_pickle=False
            ) as raw:
                np.testing.assert_array_equal(raw["reference_flux"], reference)
                np.testing.assert_array_equal(raw["flux"], curve.flux)

    def test_failed_or_empty_search_has_no_draft(self):
        null = replace(
            self.curve.subset(slice(0, 1)),
            metadata={},
            time_system="MJD_UTC",
            time=[61011.25],
        )
        ctx = {
            "program": 1018,
            "diagnostics": {"transit": {"reason": "Insufficient coverage."}},
        }
        self.assertEqual(plot_kinds(None), ["overview"])
        with unzip(evidence_zip(null, context=ctx)) as archive:
            self.assert_png(archive.read("overview.png"))
            self.assertNotIn("analysis.npz", archive.namelist())
            self.assertNotIn("submission-draft.md", archive.namelist())
            report = archive.read("report.md").decode()
            self.assertIn("Commissioning", report)
            self.assertIn("Insufficient coverage.", report)
            self.assertIn("barycentric", report)

    def test_single_dip_and_time_scale_guard(self):
        dip = {
            **self.signal,
            "kind": "single_dip",
            "period_days": None,
            "event_count": 1,
        }
        self.assertIn("No future windows", report_markdown(self.curve, dip))
        no_position = replace(self.curve, source=Source(self.curve.source_id))
        self.assertIn("No sky position was supplied", report_markdown(no_position, dip))
        self.assert_png(render_plot(self.curve, dip, kind="events"))
        with self.assertRaisesRegex(ValueError, "time systems"):
            render_plot(self.curve, {**dip, "time_system": "JD_UTC"})
        with self.assertRaisesRegex(ValueError, "another source"):
            report_markdown(self.curve, {**dip, "source_id": "elsewhere"})
        with self.assertRaisesRegex(ValueError, "unavailable"):
            render_plot(self.curve, dip, kind="residuals")

    def test_localization_file_and_atomic_export(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stamps.npz"
            np.savez(path, **stamps())
            self.assertIn("pixels", plot_kinds(self.signal, stamps=path))
            self.assert_png(
                render_plot(self.curve, self.signal, kind="pixels", stamps=path)
            )
            target = Path(folder) / "exports" / "private.zip"
            self.assertEqual(write_evidence(target, self.curve), target)
            original = target.read_bytes()
            with self.assertRaisesRegex(ValueError, "matching"):
                write_evidence(
                    target,
                    self.curve,
                    self.signal,
                    stamps={**stamps(), "error": np.ones(2)},
                )
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(list(target.parent.iterdir()), [target])

    def test_invalid_fit_falls_back_without_fabricating_a_model(self):
        with patch(
            "app.roman.transit.transit_series", side_effect=ValueError("No trend")
        ):
            with unzip(evidence_zip(self.curve, self.signal)) as archive:
                self.assertIn(
                    "Model replay unavailable", archive.read("report.md").decode()
                )
                self.assertNotIn("analysis.npz", archive.namelist())

    def test_formula_like_identifier_is_preserved_in_json_and_escaped_in_csv(self):
        curve = replace(self.curve.subset(slice(0, 20)), source=Source("=1+1"))
        with unzip(evidence_zip(curve)) as archive:
            self.assertEqual(
                json.loads(archive.read("metadata.json"))["source"]["source_id"], "=1+1"
            )
            first = next(
                csv.DictReader(io.StringIO(archive.read("input.csv").decode()))
            )
            self.assertEqual(first["source_id"], "'=1+1")
