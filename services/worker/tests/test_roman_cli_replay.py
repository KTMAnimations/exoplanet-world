"""Round trips from exported, locally synthesized WFI run ZIPs. No network."""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from app.roman import cli, replay_run
from app.roman.archive import Product
from app.roman.benchmark import demo_curve
from app.roman.files import digest, encoded, file_sha, read, save
from app.roman.pipeline import execute
from app.roman.workspace import Workspace


def _product(kind="catalog"):
    visit = "0142002002001001003"
    dataset = f"r{visit}_0001_wfi06_f146"
    name = dataset + ("_cat.parquet" if kind == "catalog" else "_cal.asdf")
    return Product(
        program=1420,
        visit_id=visit,
        dataset=dataset,
        detector="WFI06",
        band="F146",
        filename=name,
        uri=f"mast:ROMAN/product/{name}",
        size=16,
        start_utc="2027-02-12T00:01:00Z",
        end_utc="2027-02-12T00:02:10Z",
        exposure_s=66,
        ra=269.0,
        dec=-29.0,
        calibration="1.2.0",
        crds_context="roman_0104.pmap",
        filedate="2027-02-14T18:00:00Z",
        archive_id="1",
        kind=kind,
    )


def _catalog(products, sources, *, load_product, release_product, **options):
    # Exercise the real cache hash checks, then substitute a known transit
    # instead of needing an observatory Parquet series in the test suite.
    (p,) = products
    release_product(p, load_product(p))
    return [replace(demo_curve(), source=sources[0])]


class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            product = _product()
            (root / product.filename).write_bytes(b"X" * product.size)
            save(root / "selection.json", {"products": [product.to_dict()]})
            ws = Workspace(root / "original")
            original = ws.create(
                {
                    "mode": "archive",
                    "max_sources": 1,
                    "search": "transit",
                    "sources_csv": "source_id,ra_deg,dec_deg\n0005,269,-29\n",
                },
                local={
                    "manifest": str(root / "selection.json"),
                    "cache": str(root),
                    "offline": True,
                    "transit": {"min_snr": 9.5},
                    "lensing": {"min_delta_chi2": 101.0},
                },
            )
            with patch("app.roman.ingest.catalog_curves", _catalog):
                run = execute(ws, original["id"])
            if run["state"] != "complete" or not run["counts"]["signals"]:
                raise AssertionError(run)
            cls.bundle = ws.export(original["id"])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.dict(os.environ))
        self.root = Path(directory.name)
        self.zip = self.root / "original.zip"
        self.zip.write_bytes(self.bundle)
        self.ws = Workspace(self.root / "runs")
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.product = _product()
        self.file = self.cache / self.product.filename
        self.file.write_bytes(b"X" * self.product.size)
        self.enterContext(patch("app.roman.ingest.catalog_curves", _catalog))
        for endpoint in ("discover", "download"):
            self.enterContext(
                patch(
                    "app.roman.acquisition.archive." + endpoint,
                    side_effect=AssertionError("Unexpected archive request"),
                )
            )
        self.data, _ = replay_run._read_bundle(self.zip)

    def write_bundle(self, *, extra=(), raw=None):
        with zipfile.ZipFile(self.zip, "w", zipfile.ZIP_DEFLATED) as z:
            for key, record in self.data.items():
                z.writestr(key + ".json", (raw or {}).get(key, encoded(record)))
            for name in extra:
                z.writestr(name, b"Not JSON, must not be used.")

    def command(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(["--workspace", str(self.ws.root), *map(str, args)])
        self.assertEqual(status, code, err.getvalue() + out.getvalue())
        self.stderr = err.getvalue()
        return json.loads(out.getvalue()) if out.getvalue() else None

    def replay(self, *args, code=0):
        return self.command("replay", self.zip, "--cache", self.cache, *args, code=code)

    def test_targeted_archive_uses_pins_and_ignores_original_private_link(self):
        cfg = self.data["config"]
        cfg.update(visits=[self.product.visit_id], datasets=[self.product.dataset])
        self.data["provenance"]["configuration_sha256"] = digest(cfg)
        self.write_bundle(extra=("target-origin.json",))
        replay = self.replay()
        self.assertTrue(replay["replay"]["same_search_values"])
        info = self.ws.detail(replay["id"])
        self.assertNotIn("target_origin", info)
        self.assertNotIn("datasets", info["config"])
        cfg.update(datasets=[self.product.dataset.replace("_0001_", "_0002_")])
        self.data["provenance"]["configuration_sha256"] = digest(cfg)
        self.write_bundle(extra=("target-origin.json",))
        self.replay(code=1)
        self.assertIn("unrequested detector", self.stderr)

    def test_new_immutable_run_and_independent_comparison(self):
        cfg, prov = self.data["config"], self.data["provenance"]
        cfg.update(
            watch=True,
            catalog_checks=True,
            start_utc="2027-02-12T00:00:00Z",
            end_utc="2027-02-14T00:00:00Z",
        )
        prov["configuration_sha256"] = digest(cfg)
        self.data["run"].update(state="waiting", watch=True, revision=7)
        self.data["results"][0].update(
            id="previous", review={"decision": "rejected", "note": "Do not copy"}
        )
        prov["software"]["version"] = "roman-old"
        prov["software"]["modules"]["numpy"] = "old"
        prov["software"]["source_sha256"]["analysis.py"] = "a" * 64
        self.write_bundle(extra=("reviews.json", "review-history.jsonl", "paired.json"))
        before = file_sha(self.zip)
        run = self.replay("--workers", 1, "--progress")
        self.assertIn(run["id"], self.stderr)
        self.assertNotEqual(run["id"], self.data["run"]["id"])
        self.assertEqual((run["revision"], run["state"]), (1, "complete"))
        self.assertEqual(file_sha(self.zip), before)
        info = run["replay"]
        self.assertEqual(info["bundle_sha256"], before)
        self.assertEqual(info["source_revision"], 7)
        self.assertEqual(info["source_run_id"], self.data["run"]["id"])
        self.assertTrue(info["same_search_values"])
        self.assertTrue(info["same_search_settings"])
        self.assertTrue(info["same_extraction_settings"])
        self.assertEqual(info["identical"], run["counts"]["signals"])
        self.assertEqual(info["software"]["original_version"], "roman-old")
        self.assertEqual(
            info["software"]["package_changes"]["numpy"]["original"], "old"
        )
        self.assertIn("analysis.py", info["software"]["changed_files"])
        details = read(Path(info["comparison_path"]))
        self.assertEqual(details["matches"][0]["original"]["source_id"], "0005")
        self.assertNotIn("review", details["matches"][0]["original"])
        page = self.command("show", run["id"])
        self.assertEqual(page["replay"], info)
        self.assertFalse(page["config"]["watch"])
        self.assertFalse(page["config"]["catalog_checks"])
        self.assertNotIn("start_utc", page["config"])
        self.assertEqual(page["results"][0]["review"]["decision"], "unreviewed")
        local = self.ws.options(self.ws.path(run["id"]))
        self.assertTrue(local["offline"])
        self.assertEqual(local["transit"]["min_snr"], 9.5)
        self.assertEqual(local["lensing"]["min_delta_chi2"], 101.0)
        self.assertEqual(Path(local["manifest"]).parent, self.ws.root / ".replay")

    def test_resume_after_zip_removal_and_detection_of_changed_manifest(self):
        run_id = replay_run.create_replay(self.ws, self.zip, cache=self.cache)["id"]
        self.zip.unlink()
        self.ws.action(run_id, "pause")
        self.ws.action(run_id, "resume")
        pinned = Path(self.ws.options(self.ws.path(run_id))["manifest"])
        content = pinned.read_bytes()
        save(pinned, {})
        self.assertIsNone(self.command("execute", run_id, code=1))
        self.assertIn("manifest has changed", self.stderr)
        self.assertEqual(self.ws.get(run_id)["state"], "queued")
        pinned.write_bytes(content)
        local_path = self.ws.path(run_id) / "local.json"
        local = read(local_path)
        save(local_path, {**local, "offline": False})
        self.assertIsNone(self.command("execute", run_id, code=1))
        self.assertIn("replay request has changed", self.stderr)
        save(local_path, local)
        rerun = self.command("execute", run_id)
        self.assertTrue(rerun["replay"]["same_search_values"])

    def test_download_requires_opt_in_and_rejects_byte_changes(self):
        self.file.write_bytes(b"Y" * self.product.size)
        failed = self.replay(code=1)
        self.assertEqual(failed["state"], "failed")
        self.assertIn("Bytes differ", failed["error"])
        self.assertNotIn("replay", failed)
        self.file.write_bytes(b"X" * self.product.size)
        run = self.replay("--download")
        self.assertFalse(self.ws.options(self.ws.path(run["id"]))["offline"])
        self.assertTrue(run["replay"]["same_search_values"])

    def test_missing_file_keeps_the_same_pin_with_and_without_download(self):
        expected = file_sha(self.file)
        self.file.unlink()

        def download(product, cache, *, offline, expected_sha256, **ignored):
            self.assertEqual(expected_sha256, expected)
            self.assertEqual(product, self.product)
            self.assertEqual(cache, self.cache.resolve())
            if offline:
                raise ValueError("Missing cached product.")
            self.file.write_bytes(b"X" * product.size)
            return self.file

        receipt = self.data["provenance"]["receipts"][0]
        with (
            patch(
                "app.roman.acquisition.archive.download", side_effect=download
            ) as fetch,
            patch(
                "app.roman.acquisition.archive.download_receipt", return_value=receipt
            ),
        ):
            failed = self.replay(code=1)
            self.assertIn("Missing cached product", failed["error"])
            self.assertFalse(self.file.exists())
            completed = self.replay("--download")
        self.assertEqual(
            [call.kwargs["offline"] for call in fetch.call_args_list], [True, False]
        )
        self.assertTrue(completed["replay"]["same_search_values"])

    def test_image_requires_original_psf_and_keeps_ramp_policy(self):
        psf = self.root / "psf.fits"
        psf.write_bytes(b"test library")
        self.replay("--psf", psf, code=1)
        self.assertIn("Omit --psf", self.stderr)
        image = _product("image")
        cfg, prov, manifest = (
            self.data[k] for k in ("config", "provenance", "manifest")
        )
        cfg.update(product="image", ramp_policy="partial")
        prov.update(configuration_sha256=digest(cfg), psf_sha256=file_sha(psf))
        prov["receipts"][0].update(filename=image.filename, revision=image.revision)
        recipe = manifest["replay"]
        recipe["psf_sha256"] = file_sha(psf)
        del recipe["sha256"]
        recipe["sha256"] = digest(recipe)
        manifest["products"] = [image.to_dict()]
        manifest["sha256"] = {image.filename: file_sha(self.file)}
        manifest["fingerprint"] = prov["selection"] = digest([image.revision])
        self.write_bundle()
        self.replay(code=1)
        self.assertIn("matching PSF", self.stderr)
        self.replay("--psf", self.file, code=1)
        self.assertIn("matching PSF", self.stderr)
        run_id = replay_run.create_replay(self.ws, self.zip, cache=self.cache, psf=psf)[
            "id"
        ]
        self.assertEqual(self.ws.detail(run_id)["config"]["ramp_policy"], "partial")
        self.assertEqual(
            self.ws.options(self.ws.path(run_id))["psf"], str(psf.resolve())
        )

        psf.write_bytes(b"modified")
        self.command("execute", run_id, code=1)
        self.assertIn("PSF library has changed", self.stderr)

    def test_rejects_unsupported_or_inconsistent_records_before_creating(self):
        for field, mutation in (
            ("run", lambda x: x.update(state="paused")),
            ("run", lambda x: x.update(data_kind="synthetic")),
            ("config", lambda x: x.update(cache="/local/path")),
            ("manifest", lambda x: x.pop("replay")),
            ("manifest", lambda x: x["replay"].update(roster=[])),
            ("manifest", lambda x: x.update(sha256={})),
            ("manifest", lambda x: x.update(fingerprint="f" * 64)),
            ("manifest", lambda x: x["products"][0].update(filename="../x")),
            ("provenance", lambda x: x["receipts"][0].update(sha256="f" * 64)),
            ("provenance", lambda x: x["search"]["transit"].update(min_snr=5.0)),
            ("results", lambda x: x[0].update(source_id="different")),
            ("results", lambda x: x[0].update(ra_deg=120.0)),
            ("results", lambda x: x[0].update(event_count=-1)),
        ):
            with self.subTest(field=field, mutation=mutation):
                self.zip.write_bytes(self.bundle)
                self.data, _ = replay_run._read_bundle(self.zip)
                mutation(self.data[field])
                self.write_bundle()
                self.assertIsNone(self.replay(code=1))
                self.assertTrue(json.loads(self.stderr)["error"])
        self.assertEqual(self.ws.list_runs(), [])

    def test_rejects_unknown_duplicate_linked_or_oversized_members(self):
        symlink = zipfile.ZipInfo("warnings.json")
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        for name in ["../data.json", "replay.py", "dir/manifest.json", symlink]:
            with self.subTest(name=name):
                self.write_bundle(extra=(name,))
                self.replay(code=1)
                self.assertIn("unsupported entry", self.stderr)
        with self.assertWarns(UserWarning):
            self.write_bundle(extra=("run.json",))
        self.replay(code=1)
        self.assertIn("duplicated", self.stderr)
        self.write_bundle()
        with patch.dict(replay_run._LIMITS, {"config.json": 4}):
            self.replay(code=1)
            self.assertIn("Invalid size", self.stderr)
        for text in (b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":1e400}'):
            self.write_bundle(raw={"config": text})
            self.replay(code=1)
            self.assertIn("in Roman run ZIP", self.stderr)
        self.zip.write_bytes(b"broken")
        self.replay(code=1)
        self.assertIn("Unreadable", self.stderr)
        self.assertEqual(self.ws.list_runs(), [])

    def test_recovery_is_one_to_one_phase_coherent_and_time_system_specific(self):
        transit = dict(
            source_id="star",
            kind="transit",
            time_system="BJD_TDB",
            epoch=2462000.0,
            period_days=2.0,
            duration_hours=2.0,
            event_count=50,
            snr=12.0,
        )
        lens = {**transit, "kind": "short_lens", "period_days": None, "event_count": 1}
        before = [transit, {**transit, "snr": 11.0}, lens]
        after = [
            transit,
            {**transit, "period_days": 2.0018},
            {**lens, "epoch": 2462000.03},
            {**lens, "time_system": "JD_UTC"},
        ]
        result = replay_run._compare(*map(replay_run._search_values, (before, after)))
        self.assertEqual(
            result["summary"],
            dict(
                original_signals=3,
                recovered=2,
                identical=1,
                missing=1,
                additional=2,
                same_search_values=False,
            ),
        )
        self.assertEqual(result["missing"][0]["snr"], 11.0)
        reordered = replay_run._compare(
            *map(replay_run._search_values, (before, reversed(before)))
        )
        self.assertTrue(reordered["summary"]["same_search_values"])
        shifted = {**transit, "epoch": 2462004.01}
        result = replay_run._compare([transit], [shifted])
        self.assertEqual(result["summary"]["recovered"], 1)
        self.assertEqual(result["summary"]["identical"], 0)
