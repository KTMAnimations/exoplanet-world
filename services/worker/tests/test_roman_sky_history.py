"""Sky inventory metadata, pagination, bounded chunks and result ZIP replay."""

import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from app.roman import archive, mast_http
from app.roman.sky_history import sky_history

BASE = dt.datetime(2026, 9, 29, 20, 13, 59, 837000, tzinfo=dt.UTC)
POSITION = (268.294430193, -29.237240994)


def row(i, *, visit=3, program=1054, detector="WFI06", band="F146", **updates):
    visit_id = f"{program:05d}02002001001{visit:03d}"
    start = BASE + dt.timedelta(seconds=80 * i)
    return {
        "program": program,
        "detector": detector,
        "optical_element": band,
        "visit_id": visit_id,
        "fileSetName": f"r{visit_id}_{i + 1:04d}_{detector.lower()}_{band.lower()}",
        "exposure_start_time": start.isoformat(),
        "exposure_end_time": (start + dt.timedelta(seconds=69)).isoformat(),
        "access": "PUBLIC",
        "ang_sep": 0,
        "dataset_category": "detector",
        "exposure_type": "WFI_IMAGE",
        "productLevel": "1, 2, 4",
        "ArchiveFileID": 9007199254740993 + i,
        **updates,
    }


def page(*items, total=None):
    return {
        "totalResults": len(items) if total is None else total,
        "results": list(items),
    }


class SkyHistoryTests(unittest.TestCase):
    def setUp(self):
        self.query = self.enterContext(patch.object(mast_http, "query"))

    def test_footprint_across_programs_filters_and_detectors(self):
        rows = [
            row(5, program=1420, detector="WFI18", band="F062"),
            row(4, program=1018, detector="WFI18", band="F062"),
            row(3, detector="WFI15"),
            row(2, band="F087"),
            row(1, visit=9),
            row(0, visit=3, productLevel="1"),
        ]
        self.query.return_value = page(*rows)
        updates = []
        history = sky_history(*POSITION, progress=updates.append)
        self.assertEqual(history["matched_datasets"], 6)
        self.assertEqual(history["raw_only_datasets"], 1)
        self.assertEqual(len(history["groups"]), 5)
        self.assertFalse(history["truncated"])
        self.assertTrue(updates)
        group = history["groups"][-1]
        self.assertEqual(
            group["visits"], ["0105402002001001003", "0105402002001001009"]
        )
        self.assertEqual(
            group["datasets"], [r["fileSetName"] for r in reversed(rows[-2:])]
        )
        self.assertEqual(group["level_counts"], {"1": 2, "2": 1, "4": 1})
        self.assertEqual(group["first_utc"], "2026-09-29T20:13:59.837000Z")
        self.assertEqual(
            group["last_utc"], archive._stamp(BASE + dt.timedelta(seconds=149))
        )
        self.assertEqual(group["visit_count"], 2)
        self.assertEqual(group["dataset_count"], 2)
        self.assertEqual(self.query.call_count, 1)
        _, endpoint, query = self.query.call_args.args
        self.assertEqual(endpoint, "search")
        self.assertEqual(query["target"], ["268.294430193000 -29.237240994000"])
        self.assertEqual(query["radius"], 0.2)
        self.assertEqual(query["radius_units"], "arcseconds")
        self.assertEqual(
            query["conditions"],
            [{"dataset_category": "detector"}, {"exposure_type": "WFI_IMAGE"}],
        )
        self.assertEqual(query["sort_desc"], [True, True])
        self.assertNotIn("mast:ROMAN/product", json.dumps(history, allow_nan=False))

    def test_nonpublic_boundary_and_incomplete_metadata(self):
        rows = [
            row(6),
            row(5, ang_sep=0.01),
            row(4, access="RESTRICTED"),
            row(3, exposure_end_time=None),
            row(2, productLevel=None),
            row(1),
            row(0),
        ]
        self.query.return_value = page(*rows)
        summary = sky_history(
            *POSITION,
            start_utc="2026-09-29T16:13:59.837001-04:00",
            end_utc=rows[0]["exposure_start_time"],
        )
        self.assertEqual(summary["total_datasets"], 7)
        self.assertEqual(summary["scanned_datasets"], 7)
        self.assertEqual(summary["matched_datasets"], 2)
        self.assertEqual(summary["nonpublic_datasets"], 1)
        self.assertEqual(summary["excluded_datasets"], 3)
        self.assertEqual(summary["missing_end_datasets"], 1)
        self.assertEqual(summary["groups"][0]["unknown_levels"], 1)
        self.assertNotIn(rows[2]["fileSetName"], json.dumps(summary))
        self.assertFalse(summary["truncated"])

    def test_checked_cursor_and_latest_public_limit(self):
        a, b, c, d = row(3, access="RESTRICTED"), row(2), row(1), row(0)
        self.query.side_effect = [page(a, b, total=4), page(b, c, d)]
        with patch.object(archive, "_PAGE", 2):
            out = sky_history(*POSITION, limit=2)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["scanned_datasets"], 3)
        self.assertEqual(out["overlap_datasets"], 1)
        self.assertEqual(
            out["groups"][0]["datasets"], [c["fileSetName"], b["fileSetName"]]
        )
        self.assertIn(
            {"exposure_start_time": "<=2026-09-29T20:16:40"},
            self.query.call_args.args[2]["conditions"],
        )
        self.assertTrue(any("newest" in text for text in out["warnings"]))

    def test_inconsistent_boundary_never_returns_partial_success(self):
        a, b, c = row(2), row(1), row(0)
        for second in [page(c), page({**b, "ArchiveFileID": 77}, c), page(b, b, c)]:
            self.query.side_effect = [page(a, b, total=3), second]
            with (
                patch.object(archive, "_PAGE", 2),
                self.assertRaises(archive.ArchiveError),
            ):
                sky_history(*POSITION)

    def test_tied_start_times_and_additional_older_release(self):
        first = row(3, detector="WFI17")
        tied = row(3, detector="WFI03")
        older, late = row(2), row(1)
        self.query.side_effect = [
            page(first, tied, total=3),
            page(first, tied, older, late),
        ]
        with patch.object(archive, "_PAGE", 2):
            out = sky_history(*POSITION)
        self.assertEqual(out["initial_total_datasets"], 3)
        self.assertEqual(out["total_datasets"], 4)
        self.assertEqual(out["matched_datasets"], 4)
        self.assertEqual(out["overlap_datasets"], 2)
        self.assertEqual(out["page_count_changes"], 1)
        self.assertFalse(out["truncated"])
        self.assertTrue(any("count changed" in text for text in out["warnings"]))

    def test_program_detector_and_visit_mismatches_fail_closed(self):
        for bad in [
            {"program": 1420},
            {"detector": "WFI12"},
            {"visit_id": 105402002001001003},
            {"exposure_type": "WFI_SPECTRAL"},
            {"dataset_category": "mosaic"},
            {"fileSetName": "unexpected"},
            {"access": None},
            {"ang_sep": -1},
            {"ang_sep": float("nan")},
            {"exposure_end_time": "2025-12-01"},
        ]:
            self.query.return_value = page({**row(0), **bad})
            with self.subTest(bad=bad), self.assertRaises(archive.ArchiveError):
                sky_history(*POSITION)
        for bad in [page(row(1), row(2)), page(row(1), row(1))]:
            self.query.return_value = bad
            with self.assertRaises(archive.ArchiveError):
                sky_history(*POSITION)

    def test_empty_result_and_archive_failure_are_distinct(self):
        self.query.return_value = page()
        result = sky_history(*POSITION)
        self.assertEqual(result["groups"], [])
        self.assertFalse(result["truncated"])
        self.assertTrue(result["warnings"])
        self.query.side_effect = archive.ArchiveError("unavailable")
        with self.assertRaisesRegex(archive.ArchiveError, "unavailable"):
            sky_history(*POSITION)

    def test_chunk_boundaries_retain_complete_visits_and_all_datasets(self):
        for rows, lengths in [
            ([row(i, visit=i + 1) for i in reversed(range(103))], [100, 3]),
            ([row(i, visit=i // 3 + 1) for i in reversed(range(204))], [198, 6]),
            ([row(i) for i in reversed(range(205))], [200, 5]),
        ]:
            self.query.side_effect = [
                page(*rows[:128], total=len(rows)),
                page(*rows[127:]),
            ]
            out = sky_history(*POSITION)
            self.assertFalse(out["truncated"])
            groups = out["groups"]
            self.assertEqual([g["dataset_count"] for g in groups], lengths)
            self.assertEqual([g["chunk"] for g in groups], [1, 2])
            self.assertTrue(
                all(g["chunks"] == 2 and g["visit_count"] <= 100 for g in groups)
            )
            self.assertCountEqual(
                [d for g in groups for d in g["datasets"]],
                [r["fileSetName"] for r in rows],
            )
            if lengths[0] == 200:
                self.assertTrue(all(g["split_visits"] == g["visits"] for g in groups))
            else:
                self.assertFalse(set(groups[0]["visits"]) & set(groups[1]["visits"]))

    def test_scan_limit_bounds_a_private_tail(self):
        records = [row(i, access="RESTRICTED") for i in reversed(range(9))]
        self.query.side_effect = [
            page(*records[:2], total=9),
            page(*records[1:]),
            page(*records[3:]),
        ]
        with patch.object(archive, "_PAGE", 2):
            out = sky_history(*POSITION, limit=1)
        self.assertEqual(out["scanned_datasets"], 5)
        self.assertEqual(out["matched_datasets"], 0)
        self.assertTrue(out["truncated"])

    def test_input_validation_and_cancellation_before_io(self):
        for values in [
            {"ra_deg": 360},
            {"dec_deg": -91},
            {"ra_deg": float("nan")},
            {"limit": False},
            {"limit": 0},
            {"limit": 5001},
            {"start_utc": "not UTC"},
            {"start_utc": "2027-01-02", "end_utc": "2027-01-01"},
        ]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                sky_history(**{"ra_deg": POSITION[0], "dec_deg": POSITION[1], **values})

        def stop():
            raise InterruptedError()

        with self.assertRaises(InterruptedError):
            sky_history(*POSITION, cancel=stop)
        self.query.assert_not_called()


class SkyCommandTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bundle = self.root / "source.zip"
        script = Path(__file__).resolve().parents[3] / "scripts" / "roman-sky.py"
        self.main = runpy.run_path(str(script))["main"]
        self.query = self.enterContext(
            patch.object(mast_http, "query", return_value=page(row(1)))
        )

    def evidence(self, *, kind="science", damage=False):
        source = {
            "source_id": "0000000000000001234",
            "ra_deg": POSITION[0],
            "dec_deg": POSITION[1],
        }
        meta = {"source": source, "schema": "roman-evidence-v1", "data_kind": kind}
        members = {
            "metadata.json": json.dumps(meta).encode(),
            "curve.npz": b"arrays",
            "report_plot.py": b"raise RuntimeError()",
            "replay.py": b"raise RuntimeError()",
            "overview.png": b"data",
        }
        manifest = {
            "schema": "roman-evidence-v1",
            "files": {
                name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
                for name, data in members.items()
            },
        }
        if damage:
            members["curve.npz"] = b"change"
        with zipfile.ZipFile(self.bundle, "w", zipfile.ZIP_DEFLATED) as out:
            for name, data in members.items():
                out.writestr(name, data)
            out.writestr("manifest.json", json.dumps(manifest))

    def command(self, *argv):
        with (
            patch("sys.stdout", new_callable=io.StringIO) as output,
            patch("sys.stderr", new_callable=io.StringIO) as error,
        ):
            code = self.main(list(argv))
            return code, json.loads(output.getvalue() or error.getvalue())

    def test_verified_result_supplies_exact_target_and_protects_existing_output(self):
        self.evidence()
        output = self.root / "history.json"
        args = ["--result-zip", str(self.bundle), "-o", str(output)]
        status, receipt = self.command(*args)
        self.assertEqual(status, 0)
        self.assertEqual(
            hashlib.sha256(output.read_bytes()).hexdigest(), receipt["sha256"]
        )
        sky = json.loads(output.read_text())
        self.assertEqual(sky["source_id"], "0000000000000001234")
        self.assertEqual((sky["ra_deg"], sky["dec_deg"]), POSITION)
        self.assertEqual(self.command(*args)[0], 1)
        self.assertEqual(self.query.call_count, 1)

    def test_bad_zip_simulated_target_or_incomplete_position_never_query(self):
        for options in ({"damage": True}, {"kind": "synthetic"}, {"kind": ["science"]}):
            self.evidence(**options)
            status, error = self.command("--result-zip", str(self.bundle))
            self.assertEqual(status, 1)
            self.assertIn("error", error)
        self.assertEqual(self.command("--ra-deg", "267")[0], 1)
        self.assertEqual(
            self.command("--result-zip", str(self.bundle), "--dec-deg", "0")[0], 1
        )
        self.query.assert_not_called()

    def test_coordinate_cli_produces_machine_readable_history(self):
        code, result = self.command(
            "--ra-deg", "268.294430193", "--dec-deg", "-29.237240994"
        )
        self.assertEqual(code, 0)
        self.assertEqual(result["matched_datasets"], 1)
        self.assertEqual(result["groups"][0]["visits"], ["0105402002001001003"])
