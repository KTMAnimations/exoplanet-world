"""Offline checks for a fresh extraction from compatible WFI run exports."""

import io
import json
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from app.roman import combine, pipeline, replay_run
from app.roman.archive import ArchiveError, Product
from app.roman.files import digest, encoded, file_sha, read, save
from app.roman.models import LightCurve
from app.roman.workspace import Workspace


def product(i):
    visit = "0142002002001001003"
    dataset = f"r{visit}_{i:04d}_wfi06_f146"
    name = dataset + "_cat.parquet"
    return Product(
        1420,
        visit,
        dataset,
        "WFI06",
        "F146",
        name,
        "mast:ROMAN/product/" + name,
        16,
        f"2027-02-12T00:{i:02d}:00Z",
        f"2027-02-12T00:{i:02d}:50Z",
        46.0,
        269.0,
        -29.0,
        "1.2.0",
        "roman_0104.pmap",
        "2027-02-14T18:00:00Z",
        str(i),
        kind="catalog",
    )


def measurement(
    products,
    sources,
    *,
    load_product,
    release_product,
    audit,
    comparison_fields,
    **kwargs,
):
    if comparison_fields is not None:
        raise AssertionError(
            "An original window's references leaked into the joint search."
        )
    for p in products:
        release_product(p, load_product(p))
    n = len(products)
    audit["comparison_fields"] = [{"from": products[0].dataset, "count": n}]
    return [
        LightCurve(
            sources[0],
            [2461440.0 + int(p.archive_id) / 1440 for p in products],
            [1.0] * n,
            [0.001] * n,
            ["F146"] * n,
            [46.0] * n,
            [0] * n,
            "BJD_TDB",
            exposure_id=[p.dataset for p in products],
        )
    ]


def populate(cache):
    for i in range(1, 6):
        (cache / product(i).filename).write_bytes(bytes([i]) * 16)


class RunZipCase(unittest.TestCase):
    def command(self, *options, code=0, single=False):
        out, err = io.StringIO(), io.StringIO()
        argv = [
            self.a,
            *([] if single else [self.b]),
            "--cache",
            self.cache,
            "--workspace",
            self.work,
            *options,
        ]
        with redirect_stdout(out), redirect_stderr(err):
            result = combine.main(list(map(str, argv)))
        self.assertEqual(result, code, err.getvalue() + out.getvalue())
        self.stderr = err.getvalue()
        return json.loads(out.getvalue()) if out.getvalue() else None

    def edit(self, path, change):
        records, _ = replay_run._read_bundle(path)
        manifest = records["manifest"]
        provenance = records["provenance"]
        change(records)
        recipe = manifest["replay"]
        recipe.pop("sha256", None)
        recipe["sha256"] = digest(recipe)
        provenance["configuration_sha256"] = digest(records["config"])
        provenance["selection"] = manifest["fingerprint"] = digest(
            [p["revision"] for p in manifest["products"]]
        )
        with zipfile.ZipFile(path, "w") as z:
            for key, value in records.items():
                z.writestr(key + ".json", encoded(value))


class CombineTests(RunZipCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            populate(root)
            ws = Workspace(root / "original")
            cls.bundles = []
            for n, indices in enumerate(((1, 2, 3), (3, 4, 5))):
                selection = root / f"{n}.json"
                save(
                    selection,
                    {
                        "audit": {"complete": True, "scan_complete": True},
                        "products": [product(i).to_dict() for i in indices],
                    },
                )
                run = ws.create(
                    {
                        "mode": "archive",
                        "name": f"Window {n}",
                        "max_sources": n + 1,
                        "sources_csv": "source_id,ra_deg,dec_deg\n0005,269,-29\n",
                        "search": "transit",
                    },
                    local={
                        "manifest": str(selection),
                        "offline": True,
                        "cache": str(root),
                        "transit": {"min_snr": 9.5},
                    },
                )
                with patch("app.roman.ingest.catalog_curves", measurement):
                    result = pipeline.execute(ws, run["id"])
                if result["state"] != "complete":
                    raise AssertionError(result)
                cls.bundles.append(ws.export(run["id"]))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.cache = root / "cache"
        self.cache.mkdir()
        populate(self.cache)
        self.work = root / "work"
        self.a, self.b = root / "early.zip", root / "late.zip"
        self.a.write_bytes(self.bundles[0])
        self.b.write_bytes(self.bundles[1])
        self.extract = self.enterContext(
            patch("app.roman.ingest.catalog_curves", side_effect=measurement)
        )
        self.enterContext(
            patch(
                "app.roman.archive.discover",
                side_effect=AssertionError("Unexpected archive search"),
            )
        )
        self.transfer = self.enterContext(
            patch(
                "app.roman.archive.download",
                side_effect=AssertionError("Unexpected download"),
            )
        )

    def test_preview_union_and_original_provenance(self):
        before = (file_sha(self.a), file_sha(self.b))
        result = self.command()
        self.assertTrue(result["preview"])
        self.assertFalse(self.work.exists())
        self.extract.assert_not_called()
        summary = result["combination"]
        self.assertEqual(summary["unique_products"], 5)
        self.assertEqual(summary["duplicate_products"], 1)
        self.assertEqual(summary["product_bytes"], 80)
        self.assertEqual(summary["transfer_bytes"], 0)
        self.assertEqual(summary["cached_bytes"], 80)
        self.assertEqual({r["bundle_sha256"] for r in summary["inputs"]}, set(before))
        reversed_manifest, _, _ = combine.assemble([self.b, self.a])
        self.assertEqual(summary["manifest_sha256"], digest(reversed_manifest))
        self.assertEqual((file_sha(self.a), file_sha(self.b)), before)

    def test_reextract_once_from_pinned_union_and_reexport_full_lineage(self):
        before = (file_sha(self.a), file_sha(self.b))
        run = self.command("--execute", "--progress")
        self.assertEqual((run["state"], run["counts"]["exposures"]), ("complete", 5))
        self.assertIn(run["id"], self.stderr)
        self.assertEqual((file_sha(self.a), file_sha(self.b)), before)
        self.extract.assert_called_once()
        self.assertEqual(
            self.extract.call_args.args[0], [product(i) for i in range(1, 6)]
        )
        ws = Workspace(self.work)
        local = ws.options(ws.path(run["id"]))
        self.assertTrue(local["offline"])
        self.assertEqual(local["transit"]["min_snr"], 9.5)
        self.assertEqual(ws.detail(run["id"], filter="all")["results"][0]["total"], 5)
        manifest = read(Path(local["manifest"]))
        self.assertEqual(len(manifest["sha256"]), 5)
        self.assertIsNone(manifest["replay"]["comparisons"])
        self.assertIsNone(manifest["replay"]["comparison_fields"])
        info = manifest["audit"]["combination"]
        self.assertEqual(
            sorted(p["product_indices"] for p in info["inputs"]), [[0, 1, 2], [2, 3, 4]]
        )
        out = self.work / "new.zip"
        out.write_bytes(ws.export(run["id"]))
        data, _ = replay_run._read_bundle(out)
        replay_run._check_inputs(data, None)
        self.assertEqual(data["manifest"]["audit"]["combination"], info)
        self.assertEqual(data["manifest"]["replay"]["comparison_fields"][0]["count"], 5)

    def test_incompatible_roster_settings_or_duplicate_run_stop_before_transfer(self):
        for mutation in (
            lambda r: r["manifest"]["replay"]["roster"][0]["metadata"].update(
                radius_solar=2.0
            ),
            lambda r: r["config"].update(search="both"),
            lambda r: r["provenance"]["search"]["lensing"].update(min_snr=20),
            lambda r: r["run"].update(state="paused"),
            lambda r: r["manifest"].update(sha256={}),
        ):
            with self.subTest(mutation=mutation):
                self.b.write_bytes(self.bundles[1])
                self.edit(self.b, mutation)
                self.command("--execute", code=1)
        self.b.write_bytes(self.bundles[0])
        self.command(code=1)
        self.assertIn("supplied twice", self.stderr)
        self.transfer.assert_not_called()
        self.assertFalse(self.work.exists())

    def test_conflicting_revisions_or_receipted_bytes_are_rejected(self):
        def revision(r):
            new = replace(product(3), calibration="updated")
            r["manifest"]["products"][0] = new.to_dict()
            r["provenance"]["receipts"][0]["revision"] = new.revision

        def checksum(r):
            r["manifest"]["sha256"][product(3).filename] = "f" * 64
            r["provenance"]["receipts"][0]["sha256"] = "f" * 64

        for change in (revision, checksum):
            self.b.write_bytes(self.bundles[1])
            self.edit(self.b, change)
            self.command("--execute", code=1)
            self.assertIn("Conflicting metadata revisions or bytes", self.stderr)
        self.extract.assert_not_called()
        self.transfer.assert_not_called()

    def test_offline_default_cap_and_exact_download_pins(self):
        missing = [product(1), product(3)]
        expected = {}
        for p in missing:
            path = self.cache / p.filename
            expected[p.filename] = file_sha(path)
            path.unlink()
        self.assertEqual(self.command()["combination"]["transfer_bytes"], 32)
        self.command("--execute", code=1)
        self.command("--execute", "--download", code=2)
        self.command("--execute", "--max-bytes", 32, code=2)
        self.command("--execute", "--download", "--max-bytes", 31, code=1)
        self.assertIn("No downloads started", self.stderr)
        self.transfer.assert_not_called()
        self.assertFalse(self.work.exists())

        def fetch(p, cache, *, expected_sha256, max_bytes, attempts, progress):
            self.assertEqual(expected_sha256, expected[p.filename])
            self.assertEqual((max_bytes, attempts), (16, 1))
            path = cache / p.filename
            path.write_bytes(bytes([int(p.archive_id)]) * p.size)
            return path

        self.transfer.side_effect = fetch
        with patch(
            "app.roman.archive.download_receipt",
            side_effect=lambda p: {"sha256": file_sha(p)},
        ):
            run = self.command("--execute", "--download", "--max-bytes", 32)
        self.assertEqual(run["state"], "complete")
        self.assertEqual(self.transfer.call_count, 2)

    def test_altered_local_bytes_are_never_used(self):
        (self.cache / product(3).filename).write_bytes(b"!" * 16)
        self.command("--execute", "--download", "--max-bytes", 80, code=1)
        self.assertIn("Local bytes changed", self.stderr)
        self.transfer.assert_not_called()
        self.extract.assert_not_called()

    def test_executable_or_path_members_are_refused(self):
        for member in ("../x.json", "replay.py", "nested/config.json"):
            self.b.write_bytes(self.bundles[1])
            with zipfile.ZipFile(self.b, "a") as z:
                z.writestr(member, b"ignored")
            self.command("--execute", code=1)
            self.assertIn("unsupported entry", self.stderr)
        self.assertFalse(self.work.exists())

    def test_matching_psf_is_required_for_image_windows(self):
        psf = self.cache / "library.fits"
        psf.write_bytes(b"fixed calibration")

        def image(r):
            r["config"].update(product="image", ramp_policy="strict")
            manifest, prov = r["manifest"], r["provenance"]
            manifest["replay"]["psf_sha256"] = prov["psf_sha256"] = file_sha(psf)
            manifest["replay"]["comparison_fields"] = None
            prov["ingestion"].pop("comparison_fields")
            manifest["replay"]["comparisons"] = prov["comparisons"] = [
                {"source_id": "ref", "ra_deg": 269.1, "dec_deg": -29.0}
            ]
            for i, row in enumerate(manifest["products"]):
                p = Product.from_dict(row)
                name = p.dataset + "_cal.asdf"
                img = replace(
                    p, kind="image", filename=name, uri="mast:ROMAN/product/" + name
                )
                manifest["products"][i] = img.to_dict()
                manifest["sha256"][name] = manifest["sha256"].pop(p.filename)
                prov["receipts"][i].update(filename=name, revision=img.revision)

        for path in (self.a, self.b):
            self.edit(path, image)
        self.command(code=1)
        self.assertIn("matching PSF", self.stderr)
        self.assertEqual(
            self.command("--psf", psf)["combination"]["ramp_policy"], "strict"
        )
        mask = ("--exclude-dataset", product(1).dataset)
        self.command(*mask, single=True, code=1)
        self.assertIn("matching PSF", self.stderr)
        info = self.command(*mask, "--psf", psf, single=True)["sensitivity"]
        self.assertEqual(info["product"], "image")
        self.assertEqual(info["ramp_policy"], "strict")
        self.assertEqual(info["transfer_bytes"], 32)
        self.edit(self.b, lambda r: r["config"].update(ramp_policy="partial"))
        self.command("--psf", psf, code=1)
        self.assertIn("image mask", self.stderr)
        psf.write_bytes(b"changed")
        self.command("--psf", psf, code=1)
        self.assertIn("matching PSF", self.stderr)

    def test_distinct_revisions_of_a_run_and_calibration_warnings(self):
        source, _ = replay_run._read_bundle(self.a)

        def revised(r):
            r["run"].update(id=source["run"]["id"], revision=2)
            m = r["manifest"]
            product5 = replace(product(5), crds_context="different.pmap")
            m["products"][-1] = product5.to_dict()
            r["provenance"]["receipts"][-1]["revision"] = product5.revision
            m["audit"].update(truncated=True)
            m["replay"]["roster"][0]["metadata"]["roster_sha256"] = "a" * 64

        self.edit(self.b, revised)
        summary = self.command()["combination"]
        self.assertEqual(len(summary["calibrations"]), 2)
        self.assertEqual([p["revision"] for p in summary["inputs"]], [1, 2])
        self.assertTrue(any("Calibration" in v for v in summary["warnings"]))
        self.assertTrue(any("coverage" in v for v in summary["warnings"]))

    def test_unavailable_product_does_not_retry_or_queue_an_incomplete_union(self):
        (self.cache / product(2).filename).unlink()
        self.transfer.side_effect = ArchiveError("Original bytes unavailable")
        self.command("--execute", "--download", "--max-bytes", 16, code=1)
        self.assertIn("Original bytes unavailable", self.stderr)
        self.assertEqual(self.transfer.call_count, 1)
        self.assertEqual(self.transfer.call_args.kwargs["attempts"], 1)
        self.assertFalse(self.work.exists())


class SensitivityTests(RunZipCase):
    """Tiny on-disk WFI Parquet fixtures exercise the actual ensemble and replay."""

    @classmethod
    def setUpClass(cls):
        from test_roman_ingest_catalog import _rolling_products

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cls.products = _rolling_products(root)
            cls.files = {
                p.filename: (root / p.filename).read_bytes() for p in cls.products
            }
            selection = root / "full.json"
            save(
                selection,
                {
                    "audit": {"complete": True, "scan_complete": True},
                    "products": [p.to_dict() for p in cls.products],
                },
            )
            ws = Workspace(root / "original")
            run = ws.create(
                {
                    "mode": "archive",
                    "name": "Six catalog exposures",
                    "max_sources": 3,
                    "sources_csv": "source_id,ra_deg,dec_deg\n0005,10.0,0.0\n",
                    "search": "transit",
                },
                local={
                    "manifest": str(selection),
                    "offline": True,
                    "cache": str(root),
                    "transit": {"min_snr": 9.5},
                },
            )
            result = pipeline.execute(ws, run["id"])
            if result["state"] != "complete":
                raise AssertionError(result)
            cls.zip_bytes = ws.export(run["id"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.cache = root / "cache"
        self.cache.mkdir()
        for name, data in self.files.items():
            (self.cache / name).write_bytes(data)
        self.work = root / "work"
        self.a, self.b = root / "baseline.zip", root / "other.zip"
        self.a.write_bytes(self.zip_bytes)
        self.b.write_bytes(self.zip_bytes)
        self.ids = [p.dataset for p in self.products]
        self.mask = root / "mask.txt"
        self.enterContext(
            patch(
                "app.roman.archive.discover",
                side_effect=AssertionError("Archive query"),
            )
        )
        self.transfer = self.enterContext(
            patch(
                "app.roman.archive.download",
                side_effect=AssertionError("Network access"),
            )
        )

    def test_refit_excluding_anchor_and_replay_only_retained_exposures(self):
        first = self.products[0]
        before, bundle = replay_run._read_bundle(self.a)
        original = before["manifest"]
        (self.cache / first.filename).unlink()
        args = (
            "--exclude-dataset",
            first.dataset,
            "--reason",
            "Inspect the anchor exposure",
        )
        preview = self.command(*args, single=True)
        self.assertTrue(preview["preview"])
        self.assertFalse(self.work.exists())
        self.assertNotIn("combination", preview)
        run = self.command(*args, "--execute", single=True)
        self.assertEqual(run["state"], "complete", run)
        info = run["sensitivity"]
        self.assertEqual(
            info["manifest_sha256"], preview["sensitivity"]["manifest_sha256"]
        )
        self.assertEqual(
            (
                info["original_products"],
                info["retained_products"],
                info["excluded_products"],
            ),
            (6, 5, 1),
        )
        self.assertEqual(info["baseline"]["bundle_sha256"], bundle)
        self.assertEqual(info["baseline"]["selection"], original["fingerprint"])
        self.assertEqual(info["reason"], "Inspect the anchor exposure")
        self.assertEqual(
            info["excluded"][0]["sha256"], original["sha256"][first.filename]
        )
        self.assertEqual(info["excluded"][0]["revision"], first.revision)
        self.assertEqual(info["cached_bytes"], sum(p.size for p in self.products[1:]))
        self.assertEqual(info["transfer_bytes"], 0)
        self.assertEqual(run["counts"]["exposures"], 5)
        self.assertTrue(run["name"].startswith("Sensitivity 5/6"))
        ws = Workspace(self.work)
        subset = self.work / "subset.zip"
        subset.write_bytes(ws.export(run["id"]))
        data, _ = replay_run._read_bundle(subset)
        replay_run._check_inputs(data, None)
        audit = data["manifest"]["audit"]
        self.assertFalse(audit["complete"] or audit["scan_complete"])
        self.assertEqual(audit["sensitivity"]["method"], "explicit_dataset_exclusion")
        self.assertEqual(
            data["provenance"]["audit"]["sensitivity"], audit["sensitivity"]
        )
        self.assertEqual(data["manifest"]["fingerprint"], info["retained_selection"])
        self.assertEqual(
            set(data["manifest"]["sha256"]), set(self.files) - {first.filename}
        )
        self.assertEqual(
            data["manifest"]["replay"]["roster"], original["replay"]["roster"]
        )
        self.assertEqual(data["config"]["max_sources"], 3)
        self.assertEqual(data["provenance"]["ingestion"]["corrected_exposures"], 5)
        self.assertEqual(
            data["manifest"]["replay"]["comparison_fields"],
            original["replay"]["comparison_fields"],
        )
        self.assertTrue(info["comparison"]["same_extraction_settings"])
        self.assertTrue(info["comparison"]["same_search_settings"])
        self.assertEqual(info["comparison"]["source_run_id"], before["run"]["id"])
        comparison = read(Path(info["comparison"]["comparison_path"]))
        self.assertEqual(comparison["sensitivity"], audit["sensitivity"])
        self.assertEqual(info["comparison"]["method"], "explicit_dataset_exclusion")
        self.assertEqual(
            info["comparison"]["source_revision"], before["run"]["revision"]
        )
        self.assertEqual(data["results"][0]["total"], 5)
        again = replay_run.create_replay(ws, subset, cache=self.cache)
        replay = combine._execute(ws, again["id"], False)
        self.assertEqual(replay["state"], "complete")
        self.assertTrue(replay["replay"]["same_search_values"])
        self.assertEqual(file_sha(self.a), bundle)
        self.transfer.assert_not_called()

        self.b = subset
        self.command(code=1)
        self.assertIn("unmasked", self.stderr)
        self.a = subset
        self.command("--exclude-dataset", self.ids[1], single=True, code=1)
        self.assertIn("unmasked", self.stderr)

    def test_mask_exact_ids_order_and_untrusted_coverage(self):
        self.edit(
            self.a,
            lambda r: r["manifest"]["audit"].update(
                complete=True,
                returned_products=10000,
                missing_products=[self.ids[2]],
                bytes=1,
            ),
        )
        with zipfile.ZipFile(self.a, "a") as z:
            z.writestr("coverage.json", b"not a source of exposure exclusions")
        self.mask.write_bytes((self.ids[0] + "\r\n" + self.ids[1] + "\r\n").encode())
        preview = self.command(
            "--exclude-file", self.mask, "--exclude-dataset", self.ids[4], single=True
        )
        info = preview["sensitivity"]
        reverse = [arg for i in (4, 1, 0) for arg in ("--exclude-dataset", self.ids[i])]
        repeated = self.command(*reverse, single=True)
        self.assertEqual(preview, repeated)
        self.assertEqual(
            [item["dataset"] for item in info["excluded"]],
            [self.ids[i] for i in (0, 1, 4)],
        )
        self.assertEqual(info["retained_products"], 3)
        self.assertEqual(
            info["product_bytes"], sum(self.products[i].size for i in (2, 3, 5))
        )
        self.assertNotIn("coverage_confirmed", info["baseline"])
        self.assertFalse(self.work.exists())

    def test_paused_refit_resumes_with_frozen_mask_and_baseline_after_zip_removal(self):
        self.mask.write_text(self.ids[1])
        with patch.object(
            combine, "_execute", side_effect=lambda ws, rid, _: ws.action(rid, "pause")
        ):
            paused = self.command("--exclude-file", self.mask, "--execute", single=True)
        self.assertEqual(paused["state"], "paused")
        ws = Workspace(self.work)
        run_id = paused["id"]
        self.a.unlink()
        self.mask.unlink()
        ws.action(run_id, "resume")
        path = Path(paused["sensitivity"]["manifest_path"])
        saved = read(path)
        save(path, {**saved, "audit": {}})
        with self.assertRaisesRegex(ValueError, "manifest has changed"):
            combine._execute(ws, run_id, False)
        save(path, saved)
        origin = replay_run.verify_replay(ws, run_id)
        self.assertEqual(origin["sensitivity"], saved["audit"]["sensitivity"])
        self.assertEqual(origin["sensitivity"]["mask_sha256"], digest([self.ids[1]]))
        result = combine._execute(ws, run_id, False)
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["counts"]["exposures"], 5)
        self.assertEqual(result["replay"]["source_run_id"], origin["source_run_id"])
        ledger = read(Path(result["replay"]["comparison_path"]))
        self.assertEqual(ledger["sensitivity"], origin["sensitivity"])
        self.assertEqual(result["replay"]["method"], "explicit_dataset_exclusion")
        self.transfer.assert_not_called()

    def test_reject_ambiguous_or_empty_selections_before_cache_or_transfer(self):
        self.mask.write_text(self.ids[0] + "\n")
        exclude = "--exclude-dataset"
        with patch.object(
            combine, "_cache_check", side_effect=AssertionError("Cache reached")
        ):
            for args in (
                (),
                (exclude, self.ids[0], exclude, self.ids[0]),
                (exclude, self.ids[0], "--exclude-file", self.mask),
                (exclude, self.ids[0].upper()),
                (exclude, self.ids[0] + " "),
                (exclude, self.ids[0][:-1] + "*"),
                (exclude, self.ids[0].replace("_0001_", "_0009_")),
                (exclude, self.products[0].filename),
                (exclude, self.ids[0], "--reason", " "),
                (exclude, self.ids[0], "--reason", "x" * 501),
                tuple(v for data_id in self.ids for v in (exclude, data_id)),
            ):
                with self.subTest(args=args):
                    self.command(
                        *args,
                        "--execute",
                        "--download",
                        "--max-bytes",
                        999999,
                        single=True,
                        code=1,
                    )
            for payload in (
                b"",
                b"\xff",
                b"\n",
                b"\x00",
                (self.ids[0] + "\n\n").encode(),
                b"X" * (4 * 1024**2 + 1),
            ):
                self.mask.write_bytes(payload)
                self.command("--exclude-file", self.mask, single=True, code=1)
            self.command(
                "--exclude-file",
                self.mask,
                "--exclude-file",
                self.mask,
                single=True,
                code=2,
            )
            self.command(exclude, self.ids[0], code=2)
            self.command("--reason", "No IDs", code=2)
        self.transfer.assert_not_called()
        self.assertFalse(self.work.exists())

    def test_excluded_bytes_ignored_but_original_receipts_and_references_required(self):
        p = self.products[0]
        (self.cache / p.filename).write_bytes(b"bad")
        args = ("--exclude-dataset", p.dataset)
        self.assertEqual(
            self.command(*args, single=True)["sensitivity"]["transfer_bytes"], 0
        )

        def bad_anchor(r):
            fields = r["manifest"]["replay"]["comparison_fields"]
            fields[0]["anchor"]["sha256"] = "0" * 64
            fields[0].pop("sha256")
            fields[0]["sha256"] = digest(fields[0])
            r["provenance"]["ingestion"]["comparison_fields"] = fields

        for change in (
            bad_anchor,
            lambda r: r["manifest"]["sha256"].pop(p.filename),
            lambda r: r["provenance"]["receipts"].pop(0),
            lambda r: r["provenance"]["audit"].update(sensitivity={}),
            lambda r: r["config"].update(product="image", ramp_policy="strict"),
            lambda r: r["run"].update(state="cancelled"),
        ):
            self.a.write_bytes(self.zip_bytes)
            self.edit(self.a, change)
            self.command(*args, "--execute", single=True, code=1)
        self.assertFalse(self.work.exists())
        self.transfer.assert_not_called()

    def test_missing_retained_product_cap_and_signal_comparison(self):
        # Supply one synthetic baseline signal absent from the small refit.
        def mark_signal(records):
            records["results"][0].update(
                kind="single_dip", epoch=2460000.0, duration_hours=1.0, snr=8.0
            )
            records["run"]["counts"]["signals"] = 1

        self.edit(self.a, mark_signal)
        omitted, missing = self.products[:2]
        for p in (omitted, missing):
            (self.cache / p.filename).unlink()
        args = ("--exclude-dataset", omitted.dataset)
        self.assertEqual(
            self.command(*args, single=True)["sensitivity"]["transfer_bytes"],
            missing.size,
        )
        self.command(*args, "--execute", single=True, code=1)
        self.command(
            *args,
            "--execute",
            "--download",
            "--max-bytes",
            missing.size - 1,
            single=True,
            code=1,
        )
        self.assertIn("No downloads started", self.stderr)
        self.transfer.assert_not_called()
        self.assertFalse(self.work.exists())

        def fetch(p, cache, *, expected_sha256, max_bytes, attempts, progress):
            self.assertEqual((p, max_bytes, attempts), (missing, missing.size, 1))
            path = cache / missing.filename
            path.write_bytes(self.files[missing.filename])
            self.assertEqual(file_sha(path), expected_sha256)
            return path

        self.transfer.side_effect = fetch
        with patch(
            "app.roman.archive.download_receipt",
            side_effect=lambda p: {"sha256": file_sha(p)},
        ):
            run = self.command(
                *args,
                "--execute",
                "--download",
                "--max-bytes",
                missing.size,
                single=True,
            )
        self.assertEqual(run["state"], "complete")
        self.transfer.assert_called_once()
        self.assertFalse((self.cache / omitted.filename).exists())
        comparison = run["sensitivity"]["comparison"]
        self.assertEqual(
            (
                comparison["original_signals"],
                comparison["recovered"],
                comparison["missing"],
            ),
            (1, 0, 1),
        )
        ledger = read(Path(comparison["comparison_path"]))
        self.assertEqual(ledger["missing"][0]["source_id"], "0005")
