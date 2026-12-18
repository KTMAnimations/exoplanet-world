import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.browser_lco_inputs import directory_source, input_file, source_checksum


class BrowserLcoInputTests(unittest.TestCase):
    def test_browser_reduction_preserves_the_logged_failure_cause(self):
        import importlib.util
        import sys
        from contextlib import nullcontext
        from types import SimpleNamespace
        path = Path(__file__).resolve().parents[2] / 'browser_runner/engine.py'
        spec = importlib.util.spec_from_file_location('browser_failed_reduction', path)
        engine = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(engine)
        failures = [
            'EXOTIC reduction failed: NonFiniteReferenceStar: No usable target measurement was found in any retained frame.',
            'NASA catalog lookup failed: Catalog unavailable.',
            'EXOTIC reduction failed: MemoryError: Unable to allocate pixels.',
        ]
        for failure in failures:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                engine.ROOT = Path(directory)
                root = engine.ROOT / str(uuid4())
                root.mkdir()
                initialization = root / 'init.json'
                initialization.write_text(json.dumps({'user_info': {'Observing Notes': ''}}))
                def failed_run():
                    print('EXOTIC startup diagnostics')
                    print(failure, flush=True)
                    return 1
                # The engine names the job's folder in the environment, as its own interpreter expects.
                with patch.dict(os.environ), patch.dict(sys.modules, {'browser_support': SimpleNamespace(browser_progress=lambda _: nullcontext())}), \
                        patch('app.runner.inspect_observation', return_value=SimpleNamespace(initialization_path=str(initialization))), \
                        patch('app.science_protocol.record'), patch('app.planet_parameters.catalog_mode', return_value='-nasa'), \
                        patch('app.exotic_process.reduction_main', side_effect=failed_run), \
                        patch('app.runner._validate_exotic_output') as validate:
                    with self.assertRaises(ValueError) as error:
                        engine.reduce(root, {'observerCode': 'TEST', 'report': True})
                    self.assertEqual(str(error.exception), failure)
                    self.assertIn(failure, (root / 'exotic.log').read_text())
                    validate.assert_not_called()

    def test_browser_inspection_uses_the_native_directory_request_contract(self):
        import importlib.util
        from types import SimpleNamespace
        path = Path(__file__).resolve().parents[2] / 'browser_runner/engine.py'
        spec = importlib.util.spec_from_file_location('browser_directory_inspection', path)
        engine = importlib.util.module_from_spec(spec); spec.loader.exec_module(engine)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / str(uuid4()); root.mkdir()
            self.fixture(root)
            source = directory_source(root)
            (root / 'observation-review.json').write_text(json.dumps({'frames': [{'width': 17, 'height': 19}]}))
            received = []

            def inspect(request, **_):
                received.append(request)
                return SimpleNamespace(model_dump=lambda **_: {'frame_count': 3})

            engine.disk_backed = True
            with patch('app.runner.inspect_observation', side_effect=inspect), patch.object(engine, 'image_scale', return_value=1.1):
                result = engine.inspect(root, {'observerCode': 'TEST'})
            self.assertEqual(received[0].archive_path, f'{root.name}/lco.zip')
            self.assertEqual(result['sourceSha256'], source['source_sha256'])
            self.assertEqual(result['metadata']['frame_count'], 3)
            self.assertFalse((root / 'lco.zip').exists())

    def fixture(self, root):
        dataset = root / "dataset"
        (dataset / "science").mkdir(parents=True)
        selected, files = [], []
        for index in range(3):
            name = f"elp0m414-sq31-20241023-{index:04d}-e91.fits.fz"
            data = b"original-compressed-FITS-" + bytes([index])
            (dataset / "science" / name).write_bytes(data)
            selected.append({"id": index + 1, "filename": name})
            files.append({"id": index + 1, "path": "science/" + name,
                          "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        manifest = {"id": "a" * 64, "provider": "lco", "target": "WASP-12 b", "files": selected}
        provenance = {"id": manifest["id"], "files": files}
        (root / "lco-source.json").write_text(json.dumps(manifest, indent=2))
        (dataset / "lco-provenance.json").write_text(json.dumps(provenance, separators=(",", ":")))
        return manifest, provenance

    def test_original_membership_bytes_and_metadata_are_preserved_without_a_zip(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            source = directory_source(root)
            self.assertEqual(source["kind"], "lco-directory")
            self.assertEqual(source["version"], 1)
            self.assertEqual(len(source["files"]), 3)
            self.assertEqual(source["manifest_json"].encode(), (root / "lco-source.json").read_bytes())
            self.assertEqual(source["provenance_json"].encode(), (root / "dataset/lco-provenance.json").read_bytes())
            self.assertEqual(source["source_size"], sum(file["bytes"] for file in source["files"]))
            for index, record in enumerate(source["files"]):
                path, actual = input_file(root, index, source["source_sha256"])
                self.assertEqual(actual, record)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), record["sha256"])
            self.assertFalse(list(root.rglob("*.zip")))

    def test_checksum_binds_exact_metadata_and_boundaries(self):
        self.assertNotEqual(source_checksum(b"a", b"bc"), source_checksum(b"ab", b"c"))
        self.assertNotEqual(source_checksum(b"{}", b"{}"), source_checksum(b"{ }", b"{}"))
        self.assertEqual(source_checksum(b"{}", b"{}"), source_checksum(b"{}", b"{}"))

    def test_frame_requests_reuse_the_index_until_either_manifest_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            digest = directory_source(root)["source_sha256"]
            with patch("app.browser_lco_inputs.directory_source", wraps=directory_source) as reads:
                for index in range(3):
                    input_file(root, index, digest)
                self.assertEqual(reads.call_count, 1)
                for count, path in enumerate((root / "lco-source.json", root / "dataset/lco-provenance.json"), 2):
                    path.write_bytes(path.read_bytes() + b" ")
                    with self.assertRaisesRegex(ValueError, "changed during transfer"):
                        input_file(root, 0, digest)
                    self.assertEqual(reads.call_count, count)
                    digest = directory_source(root)["source_sha256"]

    def test_source_identity_and_indices_are_checked_on_every_frame_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            source = directory_source(root)
            for index in [-1, 3, True, "0"]:
                with self.subTest(index=index), self.assertRaises(ValueError):
                    input_file(root, index, source["source_sha256"])
            with self.assertRaisesRegex(ValueError, "changed during transfer"):
                input_file(root, 0, "0" * 64)
            path = root / "dataset" / source["files"][0]["path"]
            path.write_bytes(b"changed length")
            with self.assertRaisesRegex(ValueError, "unavailable or changed"):
                input_file(root, 0, source["source_sha256"])

    def test_malformed_mismatched_duplicate_and_traversing_members_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest, provenance = self.fixture(root)
            variants = []
            invalid = copy.deepcopy(provenance); invalid["id"] = "b" * 64; variants.append(invalid)
            invalid = copy.deepcopy(provenance); invalid["files"].pop(); variants.append(invalid)
            for key, value in [("path", "../private.fits"), ("bytes", True), ("bytes", 0),
                               ("sha256", "bad"), ("id", "different")]:
                invalid = copy.deepcopy(provenance); invalid["files"][0][key] = value; variants.append(invalid)
            for invalid in variants:
                (root / "dataset/lco-provenance.json").write_text(json.dumps(invalid))
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    directory_source(root)
            (root / "dataset/lco-provenance.json").write_text(json.dumps(provenance))
            for name in ["../escape-e91.fits.fz", "science/frame-e91.fits.fz", "frame-e00.fits.fz"]:
                invalid = copy.deepcopy(manifest); invalid["files"][0]["filename"] = name
                (root / "lco-source.json").write_text(json.dumps(invalid))
                with self.subTest(name=name), self.assertRaises(ValueError):
                    directory_source(root)

    def test_symlinks_and_extra_files_cannot_enter_the_transferred_dataset(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            source = directory_source(root)
            extra = root / "dataset/science/extra.fits"
            extra.write_bytes(b"extra")
            with self.assertRaisesRegex(ValueError, "does not match"):
                directory_source(root)
            extra.unlink()
            path, _ = input_file(root, 0, source["source_sha256"])
            outside = root / "outside.fits"
            path.replace(outside)
            path.symlink_to(outside)
            with self.assertRaises(ValueError):
                input_file(root, 0, source["source_sha256"])

    def test_total_sequence_bytes_do_not_impose_the_old_768_mib_cutoff(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, provenance = self.fixture(root)
            path = root / "dataset" / provenance["files"][0]["path"]
            large = 15 * 1024**3
            with path.open("r+b") as stream:
                stream.truncate(large)
            provenance["files"][0]["bytes"] = large
            (root / "dataset/lco-provenance.json").write_text(json.dumps(provenance))
            source = directory_source(root)
            self.assertGreater(source["source_size"], 15 * 1024**3)
            self.assertEqual(len(source["files"]), 3)
