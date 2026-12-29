"""Offline, paired injection experiments on saved revision fixtures."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.roman import sensitivity as audit
from app.roman.files import (
    file_sha,
    read,
    revision_dir,
    save,
    save_curve,
    source_key,
    source_path,
)
from app.roman.models import LightCurve, Source


RUN = "11111111-2222-4333-8444-555555555555"
SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "roman-sensitivity.py"
SEARCHES = (audit.TransitConfig(physical_fit=False), audit.LensConfig())


def _curve(name, *, n=35, err=0.001, flat=False, seed=34):
    rng = np.random.default_rng(seed)
    flux = np.ones(n) if flat else 1 + err * rng.normal(size=n)
    return LightCurve(
        Source(name),
        2461700 + np.arange(n) / 96,
        flux,
        np.full(n, err),
        np.full(n, "F146"),
        np.full(n, 66.0),
        np.zeros(n),
        "BJD_TDB",
        extras={"aperture_flux": flux.copy(), "centroid_dx": np.zeros(n)},
    )


def _revision(root, curves, revision=1):
    path = root / RUN
    rev = revision_dir(path, revision)
    keys = []
    for c in curves:
        key = source_key(c.source_id)
        keys.append(key)
        save_curve(source_path(rev, key).with_suffix(".npz"), c)
    saved = {
        "id": RUN,
        "mode": "upload",
        "state": "complete",
        "revision": revision,
        "data_kind": "unknown",
        "name": "/private/source/list",
        "counts": {"sources": len(keys), "exposures": 35},
    }
    save(path / "state.json", saved)
    save(rev / "completed.json", saved)
    save(
        rev / "provenance.json",
        {
            "search": {"transit": SEARCHES[0], "lensing": SEARCHES[1]},
            "software": {"version": "fixture"},
            "private": str(root),
        },
    )
    save(rev / "inventory.json", {"keys": keys, "measurements": ["never/read/this"]})
    return rev


def _quiet():
    return {"signals": [], "periodic_grid": "scanned", "errors": {}}


def _snapshot(path):
    return {
        p: (p.stat().st_mtime_ns, file_sha(p)) for p in path.rglob("*") if p.is_file()
    }


class SensitivityTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve() / "workspace"

    def test_paired_searches_on_long_curve_recover_known_events(self):
        c = _curve("clean-medium", n=1100, err=0.0008)
        _revision(self.root, [c])
        before = _snapshot(self.root)
        result = audit.run_audit(
            self.root,
            RUN,
            config=audit.AuditConfig(scenarios=("transit", "short_lens")),
        )
        summary, row = result["summary"], result["records"][0]
        self.assertEqual(before, _snapshot(self.root))
        self.assertEqual(summary["failures"], 0)
        self.assertFalse(summary["search_settings"]["transit"]["physical_fit"])
        self.assertEqual(summary["originals"]["alert"]["count"], 0)
        self.assertEqual(row["control"]["status"], "ok")
        self.assertEqual(summary["negative_control"]["alert"]["total"], 1)
        for name, score in summary["scenarios"].items():
            self.assertEqual(score["testable_recovery"]["count"], 1)
            self.assertEqual(score["quiet_source_recovery"]["total"], 1)
            self.assertEqual(score["testable_recovery"]["ci95"][1], 1.0)
            case = row["scenarios"][name]
            self.assertEqual(case["match"]["class"], "strict")
            self.assertEqual(case["outcome"], "recovered")
            self.assertNotEqual(case["trial_sha256"], row["input_sha256"])
        text = json.dumps(result, allow_nan=False)
        for value in (str(self.root), "/private/", c.source_id):
            self.assertNotIn(value, text)

    def test_uniform_selection_scans_full_inventory_and_replays_by_source(self):
        curves = [_curve(f"src-{j}", err=0.001 * (j + 1)) for j in range(21)]
        rev = _revision(self.root, curves)
        cfg = audit.AuditConfig(seed=7842, sources=5, scenarios=("transit",))
        with patch.object(audit, "_search", return_value=_quiet()):
            a = audit.run_audit(self.root, RUN, config=cfg)
            keys = read(rev / "inventory.json")["keys"]
            save(rev / "inventory.json", {"keys": keys[::-1]})
            self.assertEqual(a, audit.run_audit(self.root, RUN, config=cfg))
            b = audit.run_audit(
                self.root,
                RUN,
                config=replace(cfg, sources=10, scenarios=("short_lens", "transit")),
            )
            other = audit.run_audit(self.root, RUN, config=replace(cfg, seed=74))
        chosen = [r["source_key"] for r in a["records"]]
        self.assertEqual(
            chosen,
            sorted(keys, key=lambda k: audit._number("priority", cfg.seed, k))[:5],
        )
        self.assertNotEqual(chosen, keys[:5])
        self.assertNotEqual(chosen, [r["source_key"] for r in other["records"]])
        self.assertEqual(len(set(chosen)), 5)
        for first, larger in zip(a["records"], b["records"]):
            self.assertEqual(first["source_key"], larger["source_key"])
            self.assertEqual(
                first["scenarios"]["transit"], larger["scenarios"]["transit"]
            )

    def test_precision_sampling_preserves_marginal_probabilities(self):
        rev = _revision(
            self.root, [_curve(f"src-{i}", err=0.0002 * (i + 1)) for i in range(19)]
        )
        keys = read(rev / "inventory.json")["keys"]
        cfg = audit.AuditConfig(sources=7, seed=42, stratify="precision")
        selected, meta = audit._sample(rev, keys, SEARCHES, cfg, None)
        self.assertAlmostEqual(meta["inclusion_probability"], 7 / 19)
        self.assertEqual(len(selected), 7)
        self.assertEqual(sum(s["selected"] for s in meta["strata"]), 7)
        self.assertEqual(sum(s["eligible"] for s in meta["strata"]), 19)
        self.assertEqual(len({s[2] for s in selected}), 4)
        for stratum in meta["strata"]:
            self.assertLess(abs(stratum["selected"] - stratum["eligible"] * 7 / 19), 1)
        self.assertEqual(
            audit._sample(rev, keys[::-1], SEARCHES, cfg, None), (selected, meta)
        )

    def test_eligibility_reasons_and_short_visit_are_distinct_from_misses(self):
        bad = _curve("bad")
        flat = _curve("flat", flat=True)
        diff = replace(_curve("ref"), flux_kind="difference")
        _revision(
            self.root,
            [
                flat,
                replace(bad, quality=np.ones(35)),
                diff,
                _curve("short", n=11),
                replace(_curve("invalid"), flux=-np.ones(35)),
                replace(
                    _curve("usable"), flux_kind="difference", reference_flux=np.ones(35)
                ),
            ],
        )
        with patch.object(audit, "_search", return_value=_quiet()):
            r = audit.run_audit(self.root, RUN)
        s = r["summary"]
        self.assertEqual(
            s["sampling"]["excluded"],
            {
                "no_valid_points": 1,
                "missing_reference": 1,
                "too_few_primary_points": 1,
                "invalid_filter_baseline": 1,
            },
        )
        self.assertEqual(s["sampling"]["selected"], 2)
        self.assertGreaterEqual(s["negative_control"]["status"]["unchanged"], 1)
        transit = s["scenarios"]["transit"]
        self.assertEqual(transit["paired_outcomes"], {"uncovered": 2})
        self.assertEqual(transit["covered"]["total"], 2)
        self.assertEqual(
            transit["testable_recovery"],
            {"count": 0, "total": 0, "rate": None, "ci95": None},
        )
        self.assertEqual(transit["all_paired_success"]["rate"], 0)

    def test_every_search_uses_the_same_channels_and_frozen_settings(self):
        c = _curve("target-78")
        _revision(self.root, [c])

        def branch(curve, *, config):
            self.assertNotIn("aperture_flux", curve.extras)
            self.assertIn("centroid_dx", curve.extras)
            self.assertTrue(np.array_equal(curve.error, c.error))
            self.assertTrue(np.array_equal(curve.quality, c.quality))
            self.assertTrue(np.array_equal(curve.time, c.time))
            return {
                "signals": [],
                "diagnostics": {
                    "passes": [{"trial_periods": 12, "periodic_skipped": "budget"}]
                },
            }

        with (
            patch.object(audit, "search_transits", side_effect=branch) as transits,
            patch.object(audit, "search_lensing", side_effect=branch) as lenses,
        ):
            r = audit.run_audit(self.root, RUN)
        self.assertEqual(transits.call_count, 6)
        self.assertEqual(lenses.call_count, 6)
        for calls in (transits.call_args_list, lenses.call_args_list):
            self.assertTrue(np.array_equal(calls[0].args[0].flux, c.flux))
            self.assertEqual(len({id(x.kwargs["config"]) for x in calls}), 1)
        self.assertEqual(
            r["summary"]["originals"]["periodic_grid"], {"budget_exceeded": 1}
        )

    def test_preexisting_alias_wrong_phase_and_unresolved_lenses(self):
        truth = {
            "family": "transit",
            "duration_hours": 2.0,
            "epoch": 2461600.0,
            "period_days": 2.0,
            "depth": 0.01,
        }
        window = {
            "covered": True,
            "first_cycle": 0,
            "last_cycle": 4,
            "resolved_cycles": [0, 1, 3, 4],
        }
        good = {
            "kind": "transit",
            "epoch": truth["epoch"],
            "period_days": 2.0,
            "event_count": 4,
        }
        exact = {**_quiet(), "signals": [good]}
        alias = {**_quiet(), "signals": [{**good, "period_days": 1.0}]}
        wrong = {**_quiet(), "signals": [{**good, "epoch": good["epoch"] + 0.25}]}
        for base in (exact, alias):
            score = audit._score(truth, window, base, exact)
            self.assertTrue(score["confounded"])
            self.assertFalse(score["testable"])
            self.assertEqual(score["outcome"], "preexisting_match")
        for trial, tag in (
            (alias, "alias"),
            (wrong, "period_only"),
            (_quiet(), "miss"),
        ):
            score = audit._score(truth, window, _quiet(), trial)
            self.assertEqual(score["outcome"], tag)
            self.assertTrue(score["testable"])
        skipped = audit._score(
            truth, window, _quiet(), {**_quiet(), "periodic_grid": "budget_exceeded"}
        )
        self.assertEqual(skipped["outcome"], "periodic_scan_skipped")
        outside = audit._score(
            truth, {**window, "within_period_limits": False}, _quiet(), _quiet()
        )
        self.assertEqual(outside["outcome"], "outside_period_limits")
        lens = {
            "family": "lens",
            "epoch": truth["epoch"],
            "duration_hours": 4,
            "t_e_days": 0.2,
        }
        trial = {
            **_quiet(),
            "signals": [
                {
                    "kind": "short_lens",
                    "epoch": lens["epoch"],
                    "duration_hours": 4,
                    "vetting_status": "unresolved_variability",
                }
            ],
        }
        score = audit._score(lens, window, _quiet(), trial)
        self.assertEqual(score["match"]["class"], "strict")
        self.assertEqual(score["outcome"], "unresolved_lens")

    def test_peak_support_does_not_imply_a_measured_crossing_time(self):
        # An unclassified event must not earn "long" credit by default.
        truth = dict(family="lens", epoch=42, duration_hours=3, t_e_days=5, short=False)
        window = dict(covered=True, reason="covered")
        results = []
        for status, te in (
            ("unconstrained", 450),
            ("threshold_overlap", 2),
            ("provisional", 5),
        ):
            signal = dict(
                kind="microlensing",
                epoch=42,
                duration_hours=3,
                t_e_days=te,
                timescale_status=status,
                vetting_status="candidate",
            )
            trial = {**_quiet(), "signals": [signal]}
            row = audit._score(truth, window, _quiet(), trial)
            self.assertEqual(row["outcome"], "recovered")
            self.assertEqual(
                "timescale_class_match" in row["match"], status == "provisional"
            )
            results.append(
                dict(status="ok", truth=truth, window=window, prior_alert=False, **row)
            )
        result = audit._scenario(results)
        self.assertEqual(result["testable_recovery"]["count"], 3)
        report = result["lens_characterization"]
        self.assertEqual(report["classified_timescale"]["count"], 1)
        self.assertEqual(report["classified_timescale"]["total"], 3)
        self.assertEqual(report["correct_among_classified"]["total"], 1)
        self.assertEqual(report["correct_among_classified"]["count"], 1)
        self.assertEqual(report["recovered_within_20_percent"]["count"], 1)

    def test_peak_and_wings_must_be_measured_in_one_filter(self):
        c = _curve("color", n=40)
        truth = {"family": "lens", "duration_hours": 2, "epoch": c.time[20]}
        self.assertTrue(audit._geometry(c, truth, SEARCHES)["covered"])
        disjoint = replace(c, band=np.where(np.arange(40) < 20, "F087", "F146"))
        self.assertFalse(audit._geometry(disjoint, truth, SEARCHES)["covered"])
        gap = replace(c, quality=(np.abs(c.time - truth["epoch"]) <= 0.1))
        self.assertEqual(
            audit._geometry(gap, truth, SEARCHES)["reason"], "no_peak_samples"
        )

    def test_failures_are_counted_without_coercion_to_quiet_or_miss(self):
        _revision(self.root, [_curve("star")])
        with patch.object(
            audit, "search_lensing", side_effect=ArithmeticError("private failure")
        ):
            report = audit.run_audit(self.root, RUN)
        s = report["summary"]
        self.assertEqual(s["failures"], 1)
        self.assertEqual(s["originals"]["failed"], 1)
        self.assertIsNone(s["originals"]["alert"]["rate"])
        self.assertEqual(s["scenarios"]["transit"]["status"], {"original_failed": 1})
        self.assertEqual(s["scenarios"]["transit"]["all_paired_success"]["total"], 0)
        self.assertNotIn("private failure", json.dumps(report))

    def test_pin_revision_cancel_and_reject_missing_duplicate_or_mismatched_files(self):
        rev = _revision(self.root, [_curve("old")])
        _revision(self.root, [_curve("new", n=4)], 2)
        with patch.object(audit, "_search", return_value=_quiet()):
            self.assertEqual(
                audit.run_audit(self.root, RUN)["summary"]["sampling"]["eligible"], 0
            )
            self.assertEqual(
                audit.run_audit(self.root, RUN, revision=1)["records"][0]["source_key"],
                source_key("old"),
            )
        with self.assertRaises(ValueError):
            audit.run_audit(self.root, RUN, revision=3)

        def cancel():
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            audit.run_audit(self.root, RUN, revision=1, cancel=cancel)
        key = source_key("old")
        save(rev / "inventory.json", {"keys": [key, key]})
        with self.assertRaises(ValueError):
            audit.run_audit(self.root, RUN, revision=1)
        save(rev / "inventory.json", {"keys": [key]})
        target = source_path(rev, key).with_suffix(".npz")
        save_curve(target, _curve("impostor"))
        with self.assertRaises(ValueError):
            audit.run_audit(self.root, RUN, revision=1)
        target.unlink()
        with self.assertRaises(FileNotFoundError):
            audit.run_audit(self.root, RUN, revision=1)

    def test_cli_report_is_portable_and_cannot_write_into_the_workspace(self):
        _revision(self.root, [_curve("quiet-star", flat=True)])
        before = _snapshot(self.root)
        cmd = [
            sys.executable,
            str(SCRIPT),
            "--workspace",
            str(self.root),
            "--run",
            RUN,
            "--revision",
            "1",
            "--sources",
            "1",
            "--scenario",
            "transit",
            "--quiet",
            "--summary-only",
            "--output",
        ]
        out = self.root.parent / "audit"
        good = subprocess.run(
            [*cmd, str(out)], capture_output=True, text=True, timeout=90
        )
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertFalse((out / "records.json").exists())
        text = (out / "summary.json").read_text()
        self.assertEqual(json.loads(text)["sampling"]["selected"], 1)
        self.assertNotIn(str(self.root), text)
        bad = subprocess.run(
            [*cmd, str(self.root / "unsafe")],
            capture_output=True,
            text=True,
            timeout=90,
        )
        self.assertEqual(bad.returncode, 2)
        self.assertFalse((self.root / "unsafe").exists())
        self.assertEqual(before, _snapshot(self.root))

    def test_reject_invalid_design(self):
        for conf in [
            {"seed": -1},
            {"seed": True},
            {"sources": 0},
            {"sources": 1.2},
            {"stratify": "alerts"},
            {"scenarios": ()},
            {"scenarios": ("noise",)},
            {"scenarios": ("transit", "transit")},
        ]:
            with self.assertRaises(ValueError):
                audit.AuditConfig(**conf)
