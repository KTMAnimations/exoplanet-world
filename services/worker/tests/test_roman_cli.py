"""Local command contracts. No archive or catalog network requests."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.roman import cli


class _CommandCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.dict(os.environ))

    def command(self, *argv, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(list(argv))
        self.assertEqual(status, code, err.getvalue() + out.getvalue())
        self.stderr = err.getvalue()
        return json.loads(out.getvalue()) if out.getvalue() else None


class RomanIntegrationTests(_CommandCase):
    def test_offline_upload_and_null_result_ledger(self):
        path = self.root / "light.csv"
        header = "source_id,time,time_system,band,flux,error,exposure_s,quality"
        rows = [
            f"001,2461448.{i},BJD_TDB,F146,1.0,0.002,66,{int(i == 1)}" for i in range(6)
        ]
        path.write_text("\n".join([header, *rows]) + "\n")
        common = ["--workspace", str(self.root / "work")]
        run = self.command(*common, "run", "upload", "--curves", str(path), "--offline")
        self.assertEqual(run["state"], "complete")
        self.assertEqual(run["counts"]["searched"], 1)
        page = self.command(
            *common, "show", run["id"], "--filter", "all", "--revision", "1"
        )
        (result,) = page["results"]
        self.assertEqual(
            (result["source_id"], result["kind"], result["usable"]),
            ("001", "no_signal", 5),
        )
        out = self.root / "run.zip"
        self.command(*common, "export", run["id"], "--revision", "1", "-o", str(out))
        with zipfile.ZipFile(out) as saved:
            self.assertEqual(json.loads(saved.read("results.json")), page["results"])

    def test_demo_permutation_is_saved_on_the_requested_signal(self):
        common = ["--workspace", str(self.root / "work")]
        run = self.command(*common, "run", "demo", "--seed", "1420", "--offline")
        self.assertEqual(run["data_kind"], "synthetic")
        page = self.command(*common, "show", run["id"], "--filter", "transit")
        result = next(r for r in page["results"] if r["kind"] == "transit")
        request = [*common, "calibrate", run["id"], result["id"]]
        checked = self.command(
            *request,
            "--trials",
            "2",
            "--seed",
            "0",
            "--block-days",
            "0.25",
            "--progress",
        )
        self.assertIn("2/2", self.stderr)
        cal = checked["calibration"]
        self.assertEqual(cal["status"], "measured")
        self.assertEqual(cal["seed"], 0)
        self.assertAlmostEqual(cal["resolution"], 1 / 3)
        self.assertGreaterEqual(cal["p_value"], cal["resolution"])
        saved = self.command(*common, "inspect", run["id"], result["id"])
        self.assertEqual(saved["calibration"], cal)

    def test_empty_archive_can_be_rechecked_without_fabricating_results(self):
        discover = self.enterContext(
            patch("app.roman.acquisition.archive.discover", return_value=[])
        )
        common = ["--workspace", str(self.root / "work")]
        run = self.command(
            *common,
            "run",
            "archive",
            "--program",
            "1420",
            "--start-utc",
            "2027-02-12T00:00:00Z",
            "--end-utc",
            "2027-02-14T00:00:00Z",
        )
        self.assertEqual((run["state"], run["revision"]), ("waiting", 0))
        self.assertEqual(self.command(*common, "show", run["id"])["results"], [])
        self.command(*common, "action", run["id"], "refresh")
        again = self.command(*common, "execute", run["id"])
        self.assertEqual(again["state"], "waiting")
        self.assertEqual(again["counts"]["signals"], 0)
        self.assertEqual(discover.call_count, 2)

    def test_inventory_round_trips_into_offline_selection_without_downloading(self):
        from app.roman.archive import Product

        visit = "0105402002001002003"
        dataset = f"r{visit}_0001_wfi06_f146"
        name = dataset + "_cal.asdf"
        product = Product(
            program=1054,
            visit_id=visit,
            dataset=dataset,
            detector="WFI06",
            band="F146",
            filename=name,
            uri=f"mast:ROMAN/product/{name}",
            size=123,
            start_utc="2026-09-29T20:15:00Z",
            end_utc="2026-09-29T20:16:10Z",
            exposure_s=66,
            ra=268.2,
            dec=-29.1,
            calibration="1.2.0",
            crds_context="test",
            filedate="2026-12-08T00:00:00Z",
            archive_id="123",
        )

        def discover(program, *, visits, kind, audit, progress, **kwargs):
            self.assertEqual((program, kind, len(visits)), (1054, "image", 11))
            self.assertIn(visit, visits)
            if progress:
                progress("Metadata")
            audit.update(
                bytes=123, returned_products=1, checked_utc="2026-12-28T23:50:00Z"
            )
            return [product]

        self.enterContext(
            patch("app.roman.acquisition.archive.discover", side_effect=discover)
        )
        download = self.enterContext(patch("app.roman.acquisition.archive.download"))
        common = ["--workspace", str(self.root / "work")]
        inventory = [*common, "inventory", "commissioning", "--product", "image"]
        manifest = self.command(*inventory)
        self.assertEqual(manifest["products"], [product.to_dict()])
        self.assertEqual(manifest["summary"]["pointings"][0]["ra_deg"], product.ra)
        path = self.root / "archive.json"
        receipt = self.command(*inventory, "--progress", "-o", str(path))
        self.assertEqual(json.loads(self.stderr), {"message": "Metadata"})
        self.assertEqual(receipt["audit"]["bytes"], 123)
        self.assertEqual(
            receipt["sha256"], hashlib.sha256(path.read_bytes()).hexdigest()
        )
        self.assertEqual(json.loads(path.read_text()), manifest)
        self.assertFalse((self.root / "work").exists())
        run = self.command(
            *common, "create", "archive", "--offline", "--manifest", str(path)
        )
        cfg = self.command(*common, "show", run["id"])["config"]
        self.assertEqual(
            (cfg["program"], cfg["product"], cfg["max_exposures"]), (1054, "image", 1)
        )
        self.assertEqual(cfg["ramp_policy"], "recovered")
        download.assert_not_called()

    def test_help_from_outside_repository(self):
        script = Path(__file__).resolve().parents[3] / "scripts" / "roman.py"
        result = subprocess.run(
            [sys.executable, str(script), "run", "--help"],
            check=True,
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        self.assertIn("--workers", result.stdout)
        self.assertIn("--manifest", result.stdout)


class RomanCommandTests(_CommandCase):
    def setUp(self):
        super().setUp()
        self.ws = Mock()
        self.ws.path.return_value = self.root
        self.factory = Mock(return_value=self.ws)
        self.queued = {"id": "run-id", "state": "queued"}
        self.ws.create.return_value = self.queued
        self.work = Mock(return_value={**self.queued, "state": "complete"})
        self.enterContext(
            patch.dict(
                sys.modules,
                {
                    "app.roman.workspace": SimpleNamespace(Workspace=self.factory),
                    "app.roman.pipeline": SimpleNamespace(execute=self.work),
                },
            )
        )

    def test_no_cli_defaults_override_science_settings(self):
        self.assertEqual(
            self.command("--workspace", str(self.root), "create", "demo"), self.queued
        )
        self.factory.assert_called_once_with(self.root)
        self.ws.create.assert_called_once_with({"mode": "demo"}, local={})
        self.work.assert_not_called()

    def test_progress_and_thread_defaults_without_overwriting_user_choice(self):
        os.environ.pop("MKL_NUM_THREADS", None)
        os.environ["OMP_NUM_THREADS"] = "3"

        def work(ws, run_id, *, progress):
            print("diagnostic")
            progress({"id": run_id, "progress": 50})
            return {"id": run_id, "state": "complete"}

        self.work.side_effect = work
        response = self.command("run", "demo", "--progress", "--seed", "0", "--pretty")
        self.assertEqual(response, {"id": "run-id", "state": "complete"})
        self.assertEqual(json.loads(self.stderr.splitlines()[1])["progress"], 50)
        self.assertEqual(os.environ["MKL_NUM_THREADS"], "1")
        self.assertEqual(os.environ["OMP_NUM_THREADS"], "3")
        self.ws.create.assert_called_once_with({"mode": "demo", "seed": 0}, local={})

    def test_request_file_and_cli_overrides(self):
        request = self.root / "config.json"
        request.write_text(
            json.dumps(
                {
                    "config": {
                        "mode": "upload",
                        "search": "both",
                        "catalog_checks": True,
                    },
                    "local": {
                        "workers": 2,
                        "curves": "a.parquet",
                        "transit": {"max_signals": 2},
                    },
                }
            )
        )
        self.command(
            "run",
            "--workspace",
            str(self.root),
            "--request",
            str(request),
            "--workers",
            "3",
            "--no-catalog-checks",
            "--search",
            "lensing",
            "--mapping",
            '{"time":"mid"}',
            "--defaults",
            '{"band":"F146"}',
            "--lensing",
            '{"min_snr":10.5}',
            "--snapshot",
            "a.csv",
            "--snapshot",
            "b.json",
        )
        self.factory.assert_called_once_with(self.root)
        self.ws.create.assert_called_once_with(
            {"mode": "upload", "search": "lensing", "catalog_checks": False},
            local={
                "workers": 3,
                "curves": "a.parquet",
                "transit": {"max_signals": 2},
                "lensing": {"min_snr": 10.5},
                "mapping": {"time": "mid"},
                "defaults": {"band": "F146"},
                "snapshots": ["a.csv", "b.json"],
            },
        )
        self.work.assert_called_once_with(self.ws, "run-id", progress=None)

    def test_archive_visit_ids_and_local_products(self):
        visits = ["0105402002001002003", "0105402002001002009"]
        self.command(
            "create",
            "archive",
            "--program",
            "1054",
            "--visit",
            visits[0],
            "--visit",
            visits[1],
            "--cache",
            "cache",
            "--ra-deg",
            "268",
            "--dec-deg",
            "-29.1",
        )
        self.ws.create.assert_called_with(
            {
                "mode": "archive",
                "program": 1054,
                "visits": visits,
                "ra_deg": 268.0,
                "dec_deg": -29.1,
            },
            local={"cache": "cache"},
        )
        self.command(
            "create",
            "archive",
            "--images",
            "a.asdf",
            "b.asdf",
            "--ramp-policy",
            "recovered",
            "--sources",
            "s.csv",
            "--offline",
        )
        self.ws.create.assert_called_with(
            {"mode": "archive", "product": "image", "ramp_policy": "recovered"},
            local={"images": ["a.asdf", "b.asdf"], "sources": "s.csv", "offline": True},
        )
        self.command(
            "create",
            "commissioning",
            "--manifest",
            "m.json",
            "--cache",
            "d",
            "--offline",
        )
        self.ws.create.assert_called_with(
            {"mode": "commissioning"},
            local={"manifest": "m.json", "cache": "d", "offline": True},
        )

    def test_bad_inputs_fail_before_queueing(self):
        for argv in (
            ("run",),
            ("run", "demo", "--request", '{"config":{"mode":"archive"}}'),
            ("run", "demo", "--request", '{"config":1}'),
            ("run", "demo", "--request", '{"config":{},"config":{}}'),
            ("run", "demo", "--lensing", '{"min_snr": NaN}'),
            ("run", "archive", "--images", "a.asdf", "--product", "catalog"),
            ("run", "demo", "--max-period-days", "1e999"),
            ("fit", "run", "result", "--u0", "inf"),
            ("review", "r", "s", "confirmed"),
            ("export", "r", "s", "--revision", "2", "-o", "ignored.zip"),
            ("export", "r", "--revision", "0", "-o", "ignored.zip"),
            ("submit", "r", "s"),
        ):
            with self.subTest(argv=argv):
                self.assertIsNone(self.command(*argv, code=2))
                self.assertIn("error", json.loads(self.stderr))
        self.ws.create.assert_not_called()
        self.ws.update_result.assert_not_called()
        self.ws.export.assert_not_called()

    def test_failed_execution_still_emits_run_id_and_state(self):
        self.work.return_value = {"id": "r", "state": "failed", "error": "No data"}
        self.assertEqual(self.command("execute", "r", code=1), self.work.return_value)
        self.ws.get.return_value = self.work.return_value
        self.assertEqual(self.command("status", "r"), self.work.return_value)

    def test_interrupt_only_requests_pause_when_active(self):
        self.work.side_effect = KeyboardInterrupt
        for state in ["running", "queued", "complete", "waiting", "cancelled"]:
            self.ws.get.return_value = {"state": state}
            self.ws.action.reset_mock()
            self.assertIsNone(self.command("execute", "r", code=130))
            self.assertEqual(json.loads(self.stderr)["id"], "r")
            if state in {"running", "queued"}:
                self.ws.action.assert_called_once_with("r", "pause")
            else:
                self.ws.action.assert_not_called()

    def test_status_results_and_run_actions(self):
        self.ws.list_runs.return_value = [self.queued]
        self.assertEqual(self.command("list"), {"runs": [self.queued]})
        self.ws.detail.return_value = {"results": []}
        self.command(
            "show",
            "r",
            "--filter",
            "all",
            "--limit",
            "25",
            "--offset",
            "50",
            "--q",
            "star",
            "--revision",
            "2",
        )
        self.ws.detail.assert_called_once_with(
            "r", filter="all", offset=50, limit=25, q="star", revision=2
        )
        for disposition in (
            "rising",
            "anomaly",
            "counterpart",
            "check_field",
            "inconclusive",
        ):
            self.command("show", "r", "--filter", disposition)
            self.assertEqual(self.ws.detail.call_args.kwargs["filter"], disposition)
        self.ws.action.return_value = self.queued
        self.assertEqual(self.command("action", "r", "refresh"), self.queued)
        self.ws.action.assert_called_once_with("r", "refresh")
        self.work.assert_not_called()

    def test_check_images_forwards_only_the_explicit_local_paths_to_a_new_run(self):
        create_check = Mock(return_value={"id": "new-images"})
        self.enterContext(
            patch.dict(
                sys.modules,
                {"app.roman.image_check": SimpleNamespace(create_check=create_check)},
            )
        )
        self.command(
            "check-images",
            "original",
            "signal",
            "--ramp-policy",
            "strict",
            "--max-exposures",
            "24",
            "--cache",
            "inputs",
            "--manifest",
            "images.json",
            "--psf",
            "library.fits",
            "--offline",
        )
        create_check.assert_called_once_with(
            self.ws,
            "original",
            "signal",
            max_exposures=24,
            ramp_policy="strict",
            local={
                "cache": "inputs",
                "manifest": "images.json",
                "psf": "library.fits",
                "offline": True,
            },
        )
        self.work.assert_called_once_with(self.ws, "new-images", progress=None)

    def test_result_mutations_keep_review_note_and_use_native_epochs(self):
        self.ws.result.return_value = {"review": {"note": "Prior note"}}
        self.ws.update_result.return_value = {"id": "s"}
        self.assertEqual(self.command("inspect", "r", "s"), self.ws.result.return_value)
        self.command("review", "r", "s", "uncertain")
        self.ws.update_result.assert_called_with(
            "r",
            "s",
            {"action": "review", "decision": "uncertain", "note": "Prior note"},
        )
        self.command("review", "r", "s", "unreviewed", "--note", "")
        self.ws.update_result.assert_called_with(
            "r", "s", {"action": "review", "decision": "unreviewed", "note": ""}
        )
        self.command(
            "fit",
            "r",
            "s",
            "--epoch",
            "61200.5",
            "--no-binary",
            "--t-e-days",
            "0.2",
            "--u0",
            "0.21",
            "--anomaly-epoch",
            "61200.6",
        )
        self.ws.update_result.assert_called_with(
            "r",
            "s",
            {
                "action": "fit",
                "epoch": 61200.5,
                "t_e_days": 0.2,
                "u0": 0.21,
                "anomaly_epoch": 61200.6,
                "binary": False,
            },
        )
        self.command("catalogs", "r", "s")
        self.ws.update_result.assert_called_with("r", "s", {"action": "catalogs"})
        self.command("historical", "r", "s")
        self.ws.update_result.assert_called_with("r", "s", {"action": "historical"})
        self.ws.plot.return_value = b"history plot"
        history = self.root / "history.png"
        self.command("plot", "r", "s", "--kind", "history", "-o", str(history))
        self.ws.plot.assert_called_with("r", "s", "history")
        self.assertEqual(history.read_bytes(), b"history plot")
        csv = self.root / "input.csv"
        csv.write_text("a,b\n1,2\n", encoding="utf-8-sig")
        self.command("follow-up", "r", "s", str(csv))
        self.ws.update_result.assert_called_with(
            "r", "s", {"action": "follow_up", "light_curve_csv": "a,b\n1,2\n"}
        )

    def test_block_permutations_preserve_explicit_seed_zero_and_server_defaults(self):
        self.ws.update_result.return_value = {"id": "s", "calibration": {"trials": 12}}
        response = self.command(
            "calibrate",
            "r",
            "s",
            "--seed",
            "0",
            "--trials",
            "12",
            "--block-days",
            "0.25",
        )
        self.ws.update_result.assert_called_once_with(
            "r",
            "s",
            {"action": "calibrate", "trials": 12, "seed": 0, "block_days": 0.25},
        )
        self.assertEqual(response["calibration"]["trials"], 12)
        self.command("calibrate", "r", "s")
        self.ws.update_result.assert_called_with("r", "s", {"action": "calibrate"})

        def check(run_id, result_id, payload, *, progress):
            progress("Transit calibration 12/12")
            return {"id": result_id}

        self.ws.update_result.side_effect = check
        self.command("calibrate", "r", "s", "--trials", "12", "--progress")
        self.assertEqual(
            json.loads(self.stderr), {"message": "Transit calibration 12/12"}
        )

    def test_follow_up_retains_line_endings_and_rejects_oversized_input(self):
        path = self.root / "later.csv"
        path.write_bytes(b"a,b\r\n1,2\r\n")
        self.ws.update_result.return_value = {"id": "s"}
        self.command("follow-up", "r", "s", str(path))
        self.ws.update_result.assert_called_once_with(
            "r", "s", {"action": "follow_up", "light_curve_csv": "a,b\r\n1,2\r\n"}
        )
        with path.open("wb") as f:
            f.truncate(8 * 1024**2 + 1)
        self.command("follow-up", "r", "s", str(path), code=1)
        self.assertIn("8 MiB", json.loads(self.stderr)["error"])
        self.assertEqual(self.ws.update_result.call_count, 1)

    def test_export_receipt_no_clobber_and_explicit_replacement(self):
        output = self.root / "results" / "run.zip"
        self.ws.export.return_value = b"ABC"
        receipt = self.command("export", "r", "-o", str(output))
        self.ws.export.assert_called_with("r", None, revision=None)
        self.assertEqual(
            receipt,
            {
                "bytes": 3,
                "path": str(output),
                "sha256": hashlib.sha256(b"ABC").hexdigest(),
            },
        )
        self.ws.export.return_value = b"DEF"
        self.assertIsNone(self.command("export", "r", "s", "-o", str(output), code=1))
        self.assertIn("--force", json.loads(self.stderr)["error"])
        self.assertEqual(output.read_bytes(), b"ABC")
        self.command("export", "r", "s", "-o", str(output), "--force")
        self.ws.export.assert_called_with("r", "s", revision=None)
        self.assertEqual(output.read_bytes(), b"DEF")
        self.assertEqual(list(output.parent.iterdir()), [output])
        self.command("export", "r", "--revision", "2", "-o", str(output), "--force")
        self.ws.export.assert_called_with("r", None, revision=2)
        self.ws.plot.return_value = b"png"
        picture = output.with_suffix(".png")
        self.command("plot", "r", "s", "-o", str(picture), "--kind", "events")
        self.ws.plot.assert_called_once_with("r", "s", "events")
        self.assertEqual(picture.read_bytes(), b"png")


if __name__ == "__main__":
    unittest.main()
