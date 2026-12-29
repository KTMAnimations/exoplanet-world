"""Offline integration checks over the same disk products the worker serves."""

from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.roman import acquisition
from app.roman.archive import ArchiveError, Product
from app.roman.benchmark import demo_curve
from app.roman.config import parse
from app.roman.files import load_curve, lock, record, save_curve, source_path
from app.roman.models import LightCurve, Source
from app.roman.pipeline import execute
from app.roman.workspace import Conflict, Workspace, pending

ARCHIVE = {
    "mode": "archive",
    "program": 1420,
    "start_utc": "2027-02-12T00:00:00Z",
    "end_utc": "2027-02-26T00:00:00Z",
}


def product(n=1):
    visit = "0142002002001001003"
    dataset = f"r{visit}_{n:04d}_wfi06_f146"
    name = dataset + "_cat.parquet"
    return Product(
        1420,
        visit,
        dataset,
        "WFI06",
        "F146",
        name,
        "mast:ROMAN/product/" + name,
        20,
        f"2027-02-12T00:{n:02d}:00Z",
        f"2027-02-12T00:{n + 1:02d}:08Z",
        66.0,
        269.0,
        -29.0,
        "1.2.0",
        "roman_0104.pmap",
        "2027-02-14T18:00:00Z",
        str(n),
        kind="catalog",
    )


def as_csv(curve):
    stream = io.StringIO()
    rows = csv.writer(stream)
    rows.writerow(
        (
            "source_id",
            "time",
            "time_system",
            "band",
            "flux",
            "error",
            "exposure_s",
            "quality",
        )
    )
    for i, t in enumerate(curve.time):
        rows.writerow(
            (
                curve.source_id,
                t,
                curve.time_system,
                curve.band[i],
                curve.flux[i],
                curve.error[i],
                curve.exposure_s[i],
                curve.quality[i],
            )
        )
    return stream.getvalue()


class DataTests(unittest.TestCase):
    def test_curve_roundtrip_preserves_sort_quality_extras_and_signed_reference(self):
        c = LightCurve(
            Source("../../source:00", 0.0, 90.0),
            [60002.0, 60001.0, 60003.0],
            [-2.0, 0.0, np.nan],
            [1.0, 2.0, 3.0],
            ["F146", "F146", "F087"],
            [55.0, 60.0, 60.0],
            [0, 1, 0],
            "MJD_UTC",
            "difference",
            reference_flux=[30.0, 22.0, 19.0],
            exposure_id=["0002", "0001", "0003"],
            extras={"centroid_dx": [0.3, 0.5, 0.4]},
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "curve.npz"
            save_curve(path, c)
            loaded = load_curve(path)
        self.assertEqual(loaded.source, c.source)
        self.assertEqual(loaded.valid.tolist(), [False, True, False])
        np.testing.assert_allclose(
            loaded.direct_flux, [22.0, 28.0, np.nan], equal_nan=True
        )
        np.testing.assert_allclose(loaded.extras["centroid_dx"], [0.5, 0.3, 0.4])
        self.assertEqual(loaded.subset([1]).exposure_id.tolist(), ["0002"])
        with self.assertRaises(ValueError):
            _ = replace(c, reference_flux=None).direct_flux
        for q in [[0.1, 2, 3], [-1, 0, 0], [2**32, 0, 0], [np.nan, 2, 1]]:
            with self.subTest(q=q), self.assertRaises(ValueError):
                replace(c, quality=q)
        with self.assertRaises(ValueError):
            replace(c, flux=[[1, 2, 3]])
        with self.assertRaises(ValueError):
            replace(c, time_system="unknown")
        with self.assertRaises(ValueError):
            Source("x", 1.0, None)

    def test_hosted_requests_cannot_pass_paths_or_override_client_limits(self):
        for invalid in (
            {"mode": "upload", "curves": "/only/on/server"},
            {"mode": "commissioning", "program": 1420},
            {"mode": "commissioning", "watch": True},
            {"mode": "demo", "max_sources": 1001},
            {"mode": "archive", "visits": ["123"]},
            {"mode": "archive", "visits": ["0105402002001001003"]},
            {**ARCHIVE, "product": "image", "max_exposures": 201},
            {**ARCHIVE, "start_utc": "2027-02-01"},
            {**ARCHIVE, "ra_deg": -1.0, "dec_deg": 0.0},
            {**ARCHIVE, "program": 1254},
            {**ARCHIVE, "light_curve_csv": "payload"},
            {**ARCHIVE, "ramp_policy": "partial"},
            {"mode": "demo", "min_period_days": 0.1},
            {"mode": "upload", "light_curve_csv": "x" * (8 * 1024**2 + 1)},
            {"mode": "demo", "min_snr": float("inf")},
        ):
            with self.subTest(keys=list(invalid)), self.assertRaises(ValueError):
                parse(invalid, None, hosted=True)
        with self.assertRaises(ValueError):
            parse({"mode": "demo"}, {"offline": True}, hosted=True)
        cfg, local, _, kind = parse({**ARCHIVE, "product": "image"}, None, hosted=True)
        comparison = parse(
            {**ARCHIVE, "product": "image", "ramp_policy": "uniform"}, None, hosted=True
        )
        self.assertEqual(comparison[0]["ramp_policy"], "uniform")
        self.assertEqual(
            (cfg["ramp_policy"], local, kind), ("recovered", {}, "science")
        )


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ws = Workspace(self.root)

    def test_empty_watch_release_then_recheck_changed_products_and_freeze(self):
        original = demo_curve(days=21.0)
        prefix = original.subset(original.time < original.time[0] + 14)
        w = self.ws
        cfg = {**ARCHIVE, "watch": True, "search": "transit"}
        run = w.create(cfg)["id"]
        with (
            patch.object(
                acquisition.archive,
                "discover",
                side_effect=[[], [product()], [product()], [product(), product(2)]],
            ),
            patch.object(
                acquisition, "curves", side_effect=[[prefix], [original]]
            ) as curves,
        ):
            waiting = execute(w, run)
            self.assertEqual((waiting["state"], waiting["revision"]), ("waiting", 0))
            self.assertIsNotNone(waiting["next_check"])
            self.assertFalse(pending(waiting))
            self.assertEqual(w.detail(run)["total_results"], 0)
            self.assertEqual(execute(w, run), waiting)
            w.action(run, "refresh")
            first = execute(w, run)
            self.assertEqual((first["revision"], first["state"]), (1, "waiting"))
            coverage = w.detail(run)["coverage"]
            self.assertEqual(coverage["measurements"], len(prefix.time))
            self.assertEqual(coverage["window"]["sources"], 1)
            rid = w.detail(run, filter="transit")["results"][0]["id"]
            frozen = w.result(run, rid)["signal"]
            w.update_result(
                run,
                rid,
                {
                    "action": "review",
                    "decision": "follow_up",
                    "note": "Check the next window.",
                },
            )
            w.action(run, "refresh")
            self.assertEqual(execute(w, run)["revision"], 1)
            self.assertEqual(curves.call_count, 1)
            w.action(run, "refresh")
            self.assertEqual(execute(w, run)["revision"], 2)
        prior = w.result(run, rid)
        self.assertEqual(prior["signal"], frozen)
        self.assertEqual(prior["review"]["decision"], "follow_up")
        self.assertEqual(prior["follow_up"]["new_revision"], 2)
        self.assertGreater(prior["follow_up"]["new_points"], 0)
        latest = w.detail(run, filter="transit")["results"][0]
        self.assertNotEqual(rid, latest["id"])
        self.assertEqual(latest["review"]["decision"], "unreviewed")
        self.assertEqual(
            w.detail(run, revision=1, filter="follow_up")["total_results"], 1
        )
        self.assertEqual(w.detail(run, revision=1)["latest_revision"], 2)
        with zipfile.ZipFile(io.BytesIO(w.export(run, revision=1))) as archive:
            self.assertEqual(json.loads(archive.read("run.json"))["revision"], 1)
            self.assertEqual(json.loads(archive.read("coverage.json")), coverage)
            self.assertEqual(
                len(json.loads(archive.read("manifest.json"))["products"]), 1
            )
        with self.assertRaises(FileNotFoundError):
            w.detail(run, revision=3)
        stopped = w.action(run, "stop_watch")
        self.assertFalse(stopped["watch"])
        self.assertIsNone(stopped["next_check"])

    def test_interruption_duplicate_launch_and_restart_reuse_persisted_curves(self):
        w = self.ws
        run = w.create({"mode": "demo"})["id"]
        events = []

        def pause(state):
            if state["stage"] == "search" and not events:
                events.append(state["counts"])
                w.action(run, "pause")

        self.assertEqual(execute(w, run, progress=pause)["state"], "paused")
        self.assertEqual(events[0]["searched"], 1)
        with self.assertRaises(Conflict):
            w.action(run, "pause")
        w.action(run, "resume")
        with lock(w.path(run) / ".run"):
            self.assertEqual(execute(w, run)["state"], "queued")
        with patch.object(
            acquisition, "curves", side_effect=AssertionError("repeated extraction")
        ):
            resumed = execute(Workspace(self.root), run)
        self.assertEqual(resumed["state"], "complete")
        self.assertEqual(resumed["counts"]["searched"], 2)
        self.assertEqual(resumed["revision"], 1)
        self.assertEqual(w.list_runs(), [resumed])
        self.assertEqual(
            w.detail(run, q="synthetic", filter="signals")["total_results"], 2
        )
        self.assertEqual(len(w.detail(run, limit=1)["results"]), 1)
        self.assertEqual(w.detail(run, q="absent")["total_results"], 0)
        with self.assertRaises(ValueError):
            w.detail(run, filter="unavailable")
        with self.assertRaises(FileNotFoundError):
            w.result(run, "a" * 24)
        with self.assertRaises(FileNotFoundError):
            w.get("../" + run)
        with self.assertRaises(Conflict):
            w.action(run, "refresh")

    def test_changed_archive_input_retains_incomplete_revision_and_refetches(self):
        from app.roman.archive import RevisionChanged

        w = self.ws
        for watch in (False, True):
            with self.subTest(watch=watch):
                run = w.create({**ARCHIVE, "watch": watch, "search": "transit"})["id"]
                first = product()
                current = replace(first, size=first.size + 100)
                with (
                    patch.object(
                        acquisition.archive,
                        "discover",
                        side_effect=[[first], [current]],
                    ),
                    patch.object(
                        acquisition,
                        "curves",
                        side_effect=[
                            RevisionChanged("Product replaced."),
                            [demo_curve(days=5)],
                        ],
                    ),
                ):
                    with self.assertLogs("app.roman.pipeline", level="ERROR"):
                        failed = execute(w, run)
                    self.assertEqual(failed["state"], "waiting" if watch else "failed")
                    self.assertEqual(failed["revision"], 1)
                    w.action(run, "resume" if not watch else "refresh")
                    corrected = execute(w, run)
                self.assertEqual(corrected["revision"], 2)
                self.assertEqual(corrected["counts"]["searched"], 1)
                self.assertEqual(w.detail(run, revision=1)["stage"], "incomplete")
                for revision, expected in ((1, first.size), (2, current.size)):
                    with zipfile.ZipFile(
                        io.BytesIO(w.export(run, revision=revision))
                    ) as z:
                        self.assertEqual(
                            json.loads(z.read("manifest.json"))["products"][0]["size"],
                            expected,
                        )

    def test_upgraded_worker_never_mixes_partial_analysis_with_new_code(self):
        from app.roman import pipeline

        w = self.ws
        run = w.create({"mode": "demo", "search": "transit"})["id"]

        def pause(status):
            if status["stage"] == "search":
                w.action(run, "pause")

        self.assertEqual(execute(w, run, progress=pause)["state"], "paused")
        w.action(run, "resume")
        info = pipeline.version_info()
        info["source_sha256"]["transit.py"] = "different"
        with patch.object(pipeline, "version_info", return_value=info):
            state = execute(w, run)
        self.assertEqual((state["state"], state["revision"]), ("complete", 2))
        self.assertEqual(w.detail(run, revision=1)["stage"], "incomplete")
        self.assertIn("software changed", " ".join(w.detail(run)["warnings"]))
        self.assertFalse((w.path(run) / "r000002" / "predictions.json").is_file())

    def test_retry_search_failure_without_remeasuring_original_exposures(self):
        w = self.ws
        run = w.create({"mode": "demo", "search": "transit"})["id"]
        with (
            patch(
                "app.roman.transit.search_transits", side_effect=ValueError("transient")
            ),
            self.assertLogs("app.roman", level="WARNING"),
        ):
            self.assertEqual(execute(w, run)["state"], "failed")
        w.action(run, "resume")
        with patch.object(
            acquisition, "curves", side_effect=AssertionError("Repeated extraction")
        ):
            state = execute(w, run)
        self.assertEqual(state["state"], "complete")
        self.assertEqual(state["counts"]["failed"], 0)
        self.assertEqual(state["counts"]["signals"], 1)

    def test_commissioning_manifest_is_visit_scoped(self):
        row = product().to_dict()
        old = row["visit_id"]
        unexpected = "0105402002001001077"
        converted = json.loads(json.dumps(row).replace(old, unexpected))
        converted["program"] = 1054
        converted.pop("revision")
        frozen = self.root / "frozen.json"
        frozen.write_text(json.dumps({"products": [converted]}))
        cfg, _, _, _ = parse({"mode": "commissioning"}, None, hosted=False)
        with self.assertRaisesRegex(ValueError, "outside commissioning"):
            acquisition._frozen(cfg, frozen)
        cfg["mode"] = "archive"
        products, _, _ = acquisition._frozen(cfg, frozen)
        self.assertEqual(products[0].visit_id, unexpected)

    def test_catalog_refresh_archives_previous_epoch_association(self):
        from app.roman.review import extra, save_extra

        w = self.ws
        curve = demo_curve(days=12)
        # Use a real input type with a fabricated coordinate and mock all queries.
        table = as_csv(curve).splitlines()
        text = (
            "\n".join(
                [table[0] + ",ra_deg,dec_deg"] + [v + ",142.2,-25.1" for v in table[1:]]
            )
            + "\n"
        )
        run = w.create(
            {"mode": "upload", "light_curve_csv": text, "search": "transit"}
        )["id"]
        self.assertEqual(execute(w, run)["state"], "complete")
        rid = w.detail(run)["results"][0]["id"]
        path = w.path(run)
        rev, _, _ = record(path, rid)
        save_extra(path, rid, {"catalogs": {"status": "possible_match", "checks": []}})
        history = {
            "status": "periodic_lead",
            "snapshot": {"rows": [{"mag": 16}]},
            "samples": 1,
        }
        with patch("app.roman.historical.check_history", return_value=history) as check:
            detail = w.update_result(run, rid, {"action": "historical"})
        self.assertTrue(check.call_args.kwargs["online"])
        self.assertNotIn("snapshot", detail["historical"])
        self.assertEqual(extra(rev, rid)["historical"], history)
        save_extra(path, rid, {"catalogs": {"status": "incomplete", "checks": []}})
        self.assertIsNone(w.result(run, rid)["historical"])
        self.assertTrue(
            any(
                json.loads(p.read_text()).get("historical") == history
                for p in (rev / "history" / rid).glob("*.json")
            )
        )

    def test_automatic_retry_only_on_archive_failure_when_watching(self):
        w = self.ws
        for watch in (True, False):
            run = w.create({**ARCHIVE, "watch": watch})["id"]
            with (
                patch.object(
                    acquisition.archive,
                    "discover",
                    side_effect=ArchiveError("unavailable"),
                ),
                self.assertLogs("app.roman.pipeline", level="ERROR"),
            ):
                status = execute(w, run)
            self.assertEqual(status["state"], "waiting" if watch else "failed")
            self.assertEqual(status["error"], "unavailable")
            self.assertEqual(bool(status["next_check"]), watch)

    def test_upload_followup_review_and_calibration_evidence(self):
        all_data = demo_curve(days=21.0)
        initial = all_data.time < all_data.time[0] + 14.0
        w = self.ws
        run = w.create(
            {
                "mode": "upload",
                "search": "transit",
                "light_curve_csv": as_csv(all_data.subset(initial)),
            }
        )["id"]
        self.assertEqual(execute(w, run)["state"], "complete")
        detail = w.detail(run)
        self.assertNotIn("light_curve_csv", detail["config"])
        rid = detail["results"][0]["id"]
        before = w.result(run, rid)["signal"]
        calibrated = w.update_result(
            run, rid, {"action": "calibrate", "trials": 3, "seed": 1}
        )
        self.assertEqual(calibrated["calibration"]["resolution"], 0.25)
        reply = w.update_result(
            run,
            rid,
            {
                "action": "follow_up",
                "light_curve_csv": as_csv(all_data.subset(~initial)),
            },
        )
        self.assertEqual(reply["signal"], before)
        self.assertGreater(reply["follow_up"]["event_count"], 0)
        self.assertEqual(reply["eclipse_limits"]["scope"], "observed")
        self.assertEqual(reply["later_eclipse_limits"]["scope"], "later")
        self.assertGreater(reply["eclipse_limits"]["secondary"]["upper_95_ppm"], 0)
        updated = w.update_result(run, rid, {"action": "refine"})
        self.assertEqual(updated["signal"], before)
        self.assertEqual(updated["follow_up"], reply["follow_up"])
        for name in ("eclipse_limits", "later_eclipse_limits"):
            self.assertEqual(updated[name], reply[name])
        self.assertEqual(updated["refinement"]["status"], "fitted")
        self.assertGreater(
            updated["refinement"]["signal"]["baseline_end"], before["baseline_end"]
        )
        with self.assertRaises(ValueError):
            w.update_result(
                run,
                rid,
                {
                    "action": "follow_up",
                    "light_curve_csv": as_csv(
                        replace(all_data, source=Source("other"))
                    ),
                },
            )
        w.update_result(
            run,
            rid,
            {
                "action": "review",
                "decision": "uncertain",
                "note": "Check sky position.",
            },
        )
        self.assertEqual(w.detail(run, filter="uncertain")["counts"]["reviewed"], 1)
        with zipfile.ZipFile(io.BytesIO(w.export(run, rid))) as bundle:
            self.assertIsNone(bundle.testzip())
            self.assertIn("follow-up.npz", bundle.namelist())
            self.assertIn("refined-predictions.csv", bundle.namelist())
            self.assertIn("Eclipse sensitivity", bundle.read("report.md").decode())
            self.assertEqual(
                len(
                    list(
                        csv.DictReader(
                            io.StringIO(bundle.read("eclipse-limits.csv").decode())
                        )
                    )
                ),
                8,
            )
            for name in ("eclipse_limits", "later_eclipse_limits"):
                self.assertEqual(
                    json.loads(bundle.read("metadata.json"))["context"][name],
                    reply[name],
                )
            self.assertIn("Joint transit fit", bundle.read("report.md").decode())
            self.assertNotIn(str(self.root), bundle.read("metadata.json").decode())
        rev, _, _ = record(w.path(run), rid)
        path = source_path(rev, rid[6:22]).with_suffix(".npz")
        np.testing.assert_allclose(load_curve(path).time, all_data.time[initial])
        w.update_result(
            run, rid, {"action": "review", "decision": "unreviewed", "note": ""}
        )
        self.assertEqual(w.get(run)["counts"]["reviewed"], 0)

    def test_malformed_input_never_counts_as_a_null_search(self):
        w = self.ws
        run = w.create({"mode": "upload", "light_curve_csv": "time,flux\n1,2\n"})["id"]
        with self.assertLogs("app.roman.pipeline", level="ERROR"):
            failed = execute(w, run)
        self.assertEqual(failed["state"], "failed")
        self.assertIn("error", failed)
        self.assertEqual(w.detail(run, filter="all")["total_results"], 0)


if __name__ == "__main__":
    unittest.main()
