"""Offline campaign integration tests using real local runs and deterministic light curves."""

import csv
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from app.roman import campaign, mast_cache
from app.roman.archive import Product, ArchiveError
from app.roman.benchmark import demo_curve
from app.roman.files import file_sha, lock, read, save
from app.roman.workspace import Workspace

VISIT = "0142002002001001003"


def product(detector="WFI01", n=1):
    dataset = f"r{VISIT}_{n:04d}_{detector.lower()}_f146"
    name = dataset + "_cat.parquet"
    return Product(
        1420,
        VISIT,
        dataset,
        detector,
        "F146",
        name,
        "mast:ROMAN/product/" + name,
        16,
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


def curves(products, sources, *, load_product, release_product, **options):
    for p in products:
        release_product(p, load_product(p))
    return [replace(demo_curve(), source=sources[0])]


class CampaignTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.roster = self.root / "stars.csv"
        self.roster.write_text("source_id,ra_deg,dec_deg\n0009,269,-29\n")
        self.plan = self.root / "plan.json"
        self.field = {
            "id": "north",
            "detectors": ["WFI01", "WFI02"],
            "visits": [VISIT],
            "sources": self.roster.name,
        }
        self.data = dict(
            id="survey",
            program=1420,
            band="F146",
            max_exposures=4,
            max_sources=1,
            search="transit",
            fields=[self.field],
        )
        save(self.plan, self.data)
        self.ws = Workspace(self.root / "work")
        self.folder = self.ws.root / ".campaigns" / "survey"
        self.products = {"WFI01": [product()], "WFI02": [product("WFI02")]}
        self.discover = self.enterContext(
            patch(
                "app.roman.campaign.acquisition.discover_products",
                side_effect=self.query,
            )
        )
        self.transfer = self.enterContext(
            patch("app.roman.campaign.archive.download", side_effect=self.download)
        )
        self.enterContext(
            patch(
                "app.roman.campaign.archive.download_receipt",
                side_effect=lambda path: {"sha256": file_sha(path)},
            )
        )
        self.enterContext(patch("app.roman.ingest.catalog_curves", curves))

    def query(self, cfg, **options):
        products = self.products[cfg["detector"]]
        if isinstance(products, Exception):
            raise products
        return products, dict(
            complete=bool(products),
            scan_complete=True,
            program=1420,
            band="F146",
            detector=cfg["detector"],
            kind="catalog",
            visits=cfg["visits"],
            target=None,
            bytes=sum(p.size for p in products),
            returned_products=len(products),
        )

    def download(self, p, cache, *, max_bytes, attempts, expected_sha256, progress):
        self.assertEqual((max_bytes, attempts), (p.size, 1))
        path = cache / p.filename
        path.write_bytes(b"x" * p.size)
        return path

    def command(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = campaign.main(
                [
                    str(self.plan),
                    "--workspace",
                    str(self.ws.root),
                    "--cache",
                    str(self.cache),
                    *map(str, args),
                ]
            )
        self.assertEqual(status, code, err.getvalue() + out.getvalue())
        self.stderr = err.getvalue()
        return json.loads(out.getvalue()) if out.getvalue() else None

    def cached(self):
        for rows in self.products.values():
            for p in rows:
                (self.cache / p.filename).write_bytes(b"x" * p.size)

    def test_inventory_budget_frozen_execution_and_ledger(self):
        inventory = self.command("--bytes-per-second", 10)
        self.assertEqual(inventory["cost"]["transfer_bytes"], 32)
        self.assertEqual(inventory["cost"]["estimated_transfer_seconds"], 4)
        self.assertEqual(self.ws.list_runs(), [])
        self.transfer.assert_not_called()
        self.command("--execute", "--max-bytes", 31, code=1)
        self.assertIn("Need 32 product bytes", self.stderr)
        self.transfer.assert_not_called()
        self.products["WFI02"].append(product("WFI02", 2))
        result = self.command("--execute", "--max-bytes", 32)
        self.assertEqual(result["cost"]["reserved_bytes"], 32)
        self.assertEqual(self.transfer.call_count, 2)
        self.assertEqual(self.discover.call_count, 2)
        self.assertEqual(
            [f["status"] for f in result["fields"]], ["complete", "complete"]
        )
        with Path(result["ledger_csv"]).open(newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(
            [r["row_type"] for r in rows], ["field", "field", "signal", "signal"]
        )
        signals = read(Path(result["ledger_json"]))["signals"]
        self.assertEqual(len(signals), 2)
        self.assertEqual(len({(s["run_id"], s["result_id"]) for s in signals}), 2)
        for s in signals:
            self.assertEqual(s["source_id"], "0009")
            self.assertEqual(
                (s["program"], s["data_kind"], s["partial"]), (1420, "science", False)
            )
            self.assertIn(s["result_id"], s["inspect"])
            self.assertEqual(
                self.ws.result(s["run_id"], s["result_id"])["kind"], "transit"
            )
            local = self.ws.options(self.ws.path(s["run_id"]))
            self.assertTrue(local["offline"])
            self.assertEqual(len(read(Path(local["manifest"]))["sha256"]), 1)
        s = signals[0]
        self.ws.update_result(
            s["run_id"],
            s["result_id"],
            {"action": "review", "decision": "uncertain", "note": "test"},
        )
        updated = self.command("--report")
        self.assertEqual(
            read(Path(updated["ledger_json"]))["signals"][0]["decision"], "uncertain"
        )
        self.assertEqual(self.transfer.call_count, 2)
        self.assertEqual(self.discover.call_count, 2)

    def test_resume_after_interruption_does_not_repeat_completed_fields(self):
        self.cached()
        self.command()
        run = campaign.pipeline.execute

        def interrupt(ws, run_id, **kwargs):
            if ws.detail(run_id)["config"]["detector"] == "WFI02":
                raise KeyboardInterrupt
            return run(ws, run_id, **kwargs)

        with patch("app.roman.campaign.pipeline.execute", side_effect=interrupt):
            self.command("--execute", "--max-bytes", 0, code=130)
        prior = read(self.folder / "triage.json")
        self.assertEqual([f["status"] for f in prior["fields"]], ["complete", "paused"])
        with patch("app.roman.campaign.pipeline.execute", wraps=run) as work:
            result = self.command("--resume", "--max-bytes", 0)
        self.assertEqual(work.call_count, 1)
        self.assertEqual(
            [f["status"] for f in result["fields"]], ["complete", "complete"]
        )
        self.assertEqual(
            [f["run_id"] for f in result["fields"]],
            [f["run_id"] for f in prior["fields"]],
        )
        self.transfer.assert_not_called()

    def test_cancelled_run_requires_explicit_reactivation(self):
        self.cached()
        self.command()
        with patch(
            "app.roman.campaign.pipeline.execute", side_effect=KeyboardInterrupt
        ):
            self.command("--execute", "--max-bytes", 0, code=130)
        first = read(self.folder / "triage.json")["fields"][0]
        self.ws.action(first["run_id"], "cancel")
        after = self.command("--resume", "--max-bytes", 0)
        self.assertEqual(
            [f["status"] for f in after["fields"]], ["cancelled", "complete"]
        )
        self.ws.action(first["run_id"], "resume")
        final = self.command("--execute", "--max-bytes", 0)
        self.assertEqual(final["fields"][0]["status"], "complete")
        self.assertEqual(final["fields"][0]["run_id"], first["run_id"])

    def test_refresh_skips_identical_selections_and_retains_prior_results(self):
        self.cached()
        self.command()
        result = self.command("--execute", "--max-bytes", 0)
        prior_ids = [f["run_id"] for f in result["fields"]]
        self.assertEqual(self.command("--refresh")["cost"]["pending_fields"], 0)
        self.assertEqual(
            self.command("--execute", "--max-bytes", 0)["cost"]["reserved_bytes"], 0
        )
        self.assertEqual(len(self.ws.list_runs()), 2)
        self.products["WFI02"].append(product("WFI02", 2))
        refreshed = self.command("--refresh")
        self.assertEqual(refreshed["cost"]["pending_fields"], 1)
        self.assertEqual(refreshed["cost"]["transfer_bytes"], 16)
        self.transfer.assert_not_called()
        current = self.command("--execute", "--max-bytes", 16)
        self.assertEqual(current["fields"][0]["run_id"], prior_ids[0])
        self.assertNotEqual(current["fields"][1]["run_id"], prior_ids[1])
        self.assertEqual(current["fields"][1]["prior_run_ids"], [prior_ids[1]])
        self.assertEqual(self.ws.detail(prior_ids[1])["counts"]["exposures"], 1)
        self.assertEqual(current["fields"][1]["counts"]["exposures"], 2)
        self.assertEqual(self.transfer.call_count, 1)

    def test_duplicate_aliases_and_bad_plans_fail_before_queries(self):
        other = {**self.field, "id": "south"}
        plans = [
            {**self.data, "fields": [self.field, {**other, "id": "NORTH"}]},
            {**self.data, "fields": [self.field, other]},
            {**self.data, "fields": [{**self.field, "detectors": ["WFI02", "WFI02"]}]},
            {**self.data, "fields": [{**self.field, "visits": [VISIT, VISIT]}]},
            {**self.data, "fields": [{**self.field, "visits": []}]},
            {
                **self.data,
                "fields": [{**self.field, "ra_deg": 269.0, "dec_deg": -29.0}],
            },
            {**self.data, "fields": [{**self.field, "detectors": ["WFI19"]}]},
            {**self.data, "watch": True},
            {**self.data, "id": "../bad"},
            {**self.data, "max_exposures": 0},
        ]
        for plan in plans:
            with self.subTest(plan=plan):
                save(self.plan, plan)
                self.command(code=1)
                self.assertIn("error", json.loads(self.stderr))
        self.plan.write_text('{"id":"same","id":"repeated"}')
        self.command(code=1)
        self.assertIn("Repeated JSON key", self.stderr)
        self.discover.assert_not_called()
        self.transfer.assert_not_called()

    def test_roster_plan_selection_and_local_product_changes_fail_closed(self):
        self.cached()
        result = self.command()
        original = self.roster.read_bytes()
        self.roster.write_text("source_id,ra_deg,dec_deg\n0010,269,-29\n")
        self.command("--execute", "--max-bytes", 100, code=1)
        self.assertIn("settings, roster or cache changed", self.stderr)
        self.roster.write_bytes(original)
        save(self.plan, {**self.data, "max_sources": 2})
        self.command("--execute", "--max-bytes", 100, code=1)
        self.assertIn("settings, roster or cache changed", self.stderr)
        save(self.plan, self.data)
        flat = self.cache / product().filename
        flat.write_bytes(b"y" * 16)
        self.command("--execute", "--max-bytes", 100, code=1)
        self.assertIn("Local bytes changed", self.stderr)
        flat.write_bytes(b"x" * 16)
        save(
            self.folder / "selections" / (result["fields"][0]["selection"] + ".json"),
            {},
        )
        self.command("--execute", "--max-bytes", 100, code=1)
        self.assertIn("inventory changed", self.stderr)
        self.transfer.assert_not_called()
        self.assertEqual(self.ws.list_runs(), [])

    def test_missing_and_failed_pointings_remain_in_both_ledgers(self):
        self.field.update(
            visits=[],
            ra_deg=269.0,
            dec_deg=-29.0,
            start_utc="2027-02-12T00:00:00Z",
            end_utc="2027-02-13T00:00:00Z",
        )
        save(self.plan, self.data)
        self.products = {"WFI01": [], "WFI02": ArchiveError("Temporary outage")}
        report = self.command(code=1)
        self.assertEqual([f["status"] for f in report["fields"]], ["missing", "failed"])
        self.assertTrue(all(f["partial"] for f in report["fields"]))
        self.assertEqual(self.discover.call_args.args[0]["ra_deg"], 269.0)
        with Path(report["ledger_csv"]).open(newline="") as f:
            self.assertEqual(
                [r["status"] for r in csv.DictReader(f)], ["missing", "failed"]
            )
        self.assertEqual(
            self.command("--execute", "--max-bytes", 0, code=1)["signal_count"], 0
        )
        self.transfer.assert_not_called()

    def test_shared_products_are_charged_and_attempted_once_even_on_failure(self):
        self.field["detectors"] = ["WFI01"]
        other = self.root / "other.csv"
        other.write_text("source_id,ra_deg,dec_deg\n0010,269,-29\n")
        self.data["fields"].append({**self.field, "id": "south", "sources": other.name})
        save(self.plan, self.data)
        report = self.command()
        self.assertEqual(report["cost"]["unique_products"], 1)
        self.assertEqual(report["cost"]["transfer_bytes"], 16)
        self.transfer.side_effect = ArchiveError("Public object unavailable")
        failed = self.command("--execute", "--max-bytes", 16, code=1)
        self.assertEqual(failed["cost"]["reserved_bytes"], 16)
        self.assertEqual(self.transfer.call_count, 1)
        self.assertTrue(all(f["status"] == "failed" for f in failed["fields"]))
        self.command("--execute", "--max-bytes", 16, code=1)
        self.assertEqual(self.transfer.call_count, 1)
        self.transfer.side_effect = self.download
        result = self.command("--resume", "--max-bytes", 16)
        self.assertEqual(self.transfer.call_count, 2)
        self.assertEqual(result["signal_count"], 2)

    def test_offline_inventory_requires_matching_complete_query_metadata(self):
        folder = self.root / "offline"
        folder.mkdir()
        self.cached()
        for detector in self.field["detectors"]:
            p, a = self.query({"detector": detector, "visits": [VISIT]})
            if detector == "WFI02":
                a["visits"] = []
            save(
                folder / f"north.{detector}.json",
                {"audit": a, "products": [v.to_dict() for v in p]},
            )
        report = self.command("--inventory-dir", folder, code=1)
        self.assertEqual(report["origin"], "snapshot")
        self.assertEqual([f["status"] for f in report["fields"]], ["ready", "failed"])
        self.assertEqual(report["cost"]["flat_cache_bytes"], 16)
        result = self.command("--execute", "--max-bytes", 0, code=1)
        self.assertEqual(result["fields"][0]["status"], "complete")
        self.assertEqual(result["signal_count"], 1)
        self.discover.assert_not_called()
        self.transfer.assert_not_called()

    def test_structured_cache_checks_receipts_and_rechecks_bytes_before_transfer(self):
        self.field["detectors"] = ["WFI01"]
        save(self.plan, self.data)
        p = product()
        original = b"A" * p.size
        sha = hashlib.sha256(original).hexdigest()
        root = self.cache / p.revision
        path = root / sha / p.filename
        save(root / "current.json", {"sha256": sha})
        save(
            path.with_name(path.name + ".json"),
            {
                "revision": p.revision,
                "filename": p.filename,
                "size": p.size,
                "product": p.to_dict(),
                "sha256": sha,
            },
        )
        path.write_bytes(original)
        self.transfer.side_effect = mast_cache.download
        self.enterContext(
            patch(
                "app.roman.campaign.archive.download_receipt",
                mast_cache.download_receipt,
            )
        )
        with patch(
            "app.roman.mast_http.session",
            side_effect=AssertionError("Unexpected network"),
        ):
            inv = self.command()
            self.assertEqual(inv["cost"]["verified_cache_bytes"], p.size)
            self.assertEqual(inv["cost"]["flat_cache_bytes"], 0)
            path.write_bytes(b"B" * p.size)
            self.command("--execute", "--max-bytes", 0, code=1)
            self.assertIn("No downloads started", self.stderr)
            path.write_bytes(original)
            result = self.command("--execute", "--max-bytes", 0)
        self.assertEqual(result["signal_count"], 1)

    def test_changed_revision_cannot_silently_reuse_an_older_flat_file(self):
        self.cached()
        self.command()
        before = self.command("--execute", "--max-bytes", 0)
        self.products["WFI01"] = [replace(product(), calibration="2.0.0")]
        self.command("--refresh", code=1)
        self.assertIn("previous revision", self.stderr)
        unchanged = self.command("--report")
        self.assertEqual(
            unchanged["fields"][0]["run_id"], before["fields"][0]["run_id"]
        )
        (self.cache / product().filename).write_bytes(b"z" * product().size)
        new = self.command("--refresh")
        self.assertEqual(new["cost"]["pending_fields"], 1)
        self.assertEqual(new["cost"]["transfer_bytes"], 0)
        self.transfer.assert_not_called()

    def test_concurrent_invocation_and_missing_byte_cap_are_refused(self):
        self.command()
        with lock(self.folder / ".lock"):
            self.command("--execute", "--max-bytes", 32, code=1)
            self.assertIn("already in use", self.stderr)
        for command in ("--execute", "--resume"):
            with self.assertRaises(SystemExit) as err:
                self.command(command)
            self.assertEqual(err.exception.code, 2)
        self.transfer.assert_not_called()

    def test_refresh_of_saved_inventories_stays_offline_and_includes_truncation(self):
        directory = self.root / "inventory"
        directory.mkdir()
        self.cached()
        for detector in self.field["detectors"]:
            rows, audit = self.query({"detector": detector, "visits": [VISIT]})
            audit["truncated"] = True
            save(
                directory / f"north.{detector}.json",
                {"audit": audit, "products": [r.to_dict() for r in rows]},
            )
        self.command("--inventory-dir", directory)
        result = self.command("--execute", "--max-bytes", 0)
        self.assertTrue(all(row["partial"] for row in result["fields"]))
        refreshed = self.command("--refresh")
        self.assertEqual(refreshed["cost"]["pending_fields"], 0)
        self.assertEqual(refreshed["origin"], "snapshot")
        self.discover.assert_not_called()
        self.transfer.assert_not_called()

    def test_saved_inventory_preserves_the_planned_detector_order(self):
        self.field["detectors"] = ["WFI02", "WFI01"]
        save(self.plan, self.data)
        self.cached()
        for result in (
            self.command(),
            self.command("--execute", "--max-bytes", 0),
            self.command("--refresh"),
            self.command("--report"),
        ):
            self.assertEqual(
                [r["detector"] for r in result["fields"]], self.field["detectors"]
            )

    def test_interrupted_transfer_is_paused_before_a_run_is_created(self):
        self.field["detectors"] = ["WFI01"]
        save(self.plan, self.data)
        self.command()
        self.transfer.side_effect = KeyboardInterrupt
        self.command("--execute", "--max-bytes", 16, code=130)
        self.assertEqual(self.ws.list_runs(), [])
        self.assertEqual(self.command("--report")["fields"][0]["status"], "paused")
        self.assertEqual(
            self.command("--execute", "--max-bytes", 16)["cost"]["reserved_bytes"], 0
        )
        self.assertEqual(self.transfer.call_count, 1)
        self.transfer.side_effect = self.download
        completed = self.command("--resume", "--max-bytes", 16)
        self.assertEqual(completed["fields"][0]["status"], "complete")
