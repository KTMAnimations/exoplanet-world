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


class CombineTests(unittest.TestCase):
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

    def command(self, *options, code=0):
        out, err = io.StringIO(), io.StringIO()
        argv = [
            self.a,
            self.b,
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
