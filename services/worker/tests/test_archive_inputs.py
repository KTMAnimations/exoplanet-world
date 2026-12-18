"""Archive directories with calibration role folders (ESO, NOIRLab) and the unchanged LCO/Liverpool transport."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.archive_inputs import directory_members
from app.archive_providers import (PROVIDERS, archive_dataset, calibrated_dataset, calibration_files, frame_path,
                                   import_archive, provider_for_root, staging_directory)
from app.browser_import import original, status
from app.browser_lco_inputs import directory_source, input_file, source_checksum
from app.lco_downloads import DownloadCache

SIZE = 16
BIAS, DARK_RATE = 300, 3
# A flat-field pattern; science frames record it times a constant signal.
PATTERN = (900 + 10 * ((np.arange(SIZE)[:, None] + 2 * np.arange(SIZE)[None, :]) % 20)).astype(np.int32)


def eso_name(second, millisecond=0):
    return f"SPECU1.2025-03-04T05-06-{second:02d}.{millisecond:03d}.fits.fz"


def frame_bytes(kind, exposure, pixels, second):
    header = fits.Header({"TELESCOP": "Io", "INSTRUME": "Andor iKon-L", "FILTER": "I+z", "EXPTIME": float(exposure),
                         "IMAGETYP": kind, "CCD-TEMP": -60., "DATE-OBS": f"2025-03-04T05:06:{second:02d}.000",
                         "OBJECT": "WASP-18" if kind == "LIGHT" else kind})
    raw = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(pixels.astype(np.int32), header)]).writeto(raw)
    return raw.getvalue()


def eso_frames():
    """Two biases, two darks, two flats and three science frames: science = bias + dark + flat x signal."""
    frames = []
    for index in range(2):
        frames.append(("bias", eso_name(index), frame_bytes("BIAS", 0, np.full((SIZE, SIZE), BIAS), index)))
    for index in range(2):
        frames.append(("dark", eso_name(10 + index), frame_bytes("DARK", 20, np.full((SIZE, SIZE), BIAS + DARK_RATE * 20), 10 + index)))
    for index in range(2):
        frames.append(("flat", eso_name(20 + index), frame_bytes("FLAT", 5, BIAS + DARK_RATE * 5 + 10 * PATTERN, 20 + index)))
    for index in range(3):
        frames.append(("science", eso_name(30 + index), frame_bytes("LIGHT", 20, BIAS + DARK_RATE * 20 + 2 * PATTERN, 30 + index)))
    return frames


def import_eso(root, frames=None):
    """Stage and publish a selection the way a provider module does."""
    frames = frames or eso_frames()
    manifest = {"id": "e" * 64, "provider": "eso", "target": "WASP-18 b",
                "files": [{"id": f"ADP.{index}", "filename": name, "role": role} for index, (role, name, _) in enumerate(frames)]}
    (root / "eso-source.json").write_text(json.dumps(manifest, indent=2))
    cache = DownloadCache(root, manifest, provider="eso")
    provenance = []
    for frame, (_, _, data) in zip(manifest["files"], frames):
        digest = hashlib.sha256(data).hexdigest()
        cache.write(frame, data, digest)
        provenance.append({**frame, "path": frame_path("eso", frame), "bytes": len(data), "sha256": digest})
    cache.publish({**manifest, "files": provenance})
    return manifest, provenance


def legacy_fixture(root, provider, names):
    """The fixture whose descriptors were recorded before calibration folders existed."""
    dataset = root / "dataset"
    (dataset / "science").mkdir(parents=True)
    selected, files = [], []
    for index, name in enumerate(names):
        data = b"original-compressed-FITS-" + bytes([index])
        (dataset / "science" / name).write_bytes(data)
        selected.append({"id": index + 1, "filename": name})
        files.append({"id": index + 1, "path": "science/" + name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    manifest = {"id": "a" * 64, "provider": provider, "target": "WASP-12 b", "files": selected}
    (root / f"{provider}-source.json").write_text(json.dumps(manifest, indent=2))
    (dataset / f"{provider}-provenance.json").write_text(json.dumps({"id": manifest["id"], "files": files}, separators=(",", ":")))


class ExistingDescriptorTests(unittest.TestCase):
    # Recorded with the transport as it was before role folders were added.
    EXPECTED = {
        "lco": ("lco-directory", "d02a54c6b6eebd730389b9672efc529ed57170b82ee968dbb8662ba25f65936e", 78,
                [f"elp0m414-sq31-20241023-{index:04d}-e91.fits.fz" for index in range(3)]),
        "liverpool": ("liverpool-directory", "bb2929be28449611444feca0123404ebd1d570dac2d9f3685930763203512329", 52,
                      ["h_e_20201221_117_1_1_1.fits.gz", "q_e_20201221_118_1_1_1.fits"]),
    }

    def test_lco_and_liverpool_descriptors_and_checksums_are_unchanged(self):
        for provider, (kind, checksum, size, names) in self.EXPECTED.items():
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                legacy_fixture(root, provider, names)
                source = directory_source(root, provider=provider)
                self.assertEqual(list(source), ["version", "kind", "source_sha256", "source_size", "manifest_json", "provenance_json", "files"])
                self.assertEqual((source["version"], source["kind"], source["source_sha256"], source["source_size"]), (1, kind, checksum, size))
                for index, (record, name) in enumerate(zip(source["files"], names)):
                    data = b"original-compressed-FITS-" + bytes([index])
                    self.assertEqual(record, {"index": index, "path": "science/" + name, "bytes": len(data),
                                              "sha256": hashlib.sha256(data).hexdigest()})
                self.assertTrue(calibrated_dataset(root / "dataset"))
                self.assertEqual(calibration_files(root / "dataset"), [])
                self.assertTrue(directory_members(root / "dataset" / f"{provider}-provenance.json", root / "dataset"))

    def test_checksum_prefixes_are_unchanged(self):
        self.assertEqual(PROVIDERS["lco"]["checksum_prefix"], b"exoplanet-lco-directory-v1\n")
        self.assertEqual(PROVIDERS["liverpool"]["checksum_prefix"], b"exoplanet-liverpool-directory-v1\n")
        self.assertEqual(source_checksum(b"{}", b"{}"), source_checksum(b"{}", b"{}", provider="lco"))
        digests = {source_checksum(b"{}", b"{}", provider=provider) for provider in PROVIDERS}
        self.assertEqual(len(digests), len(PROVIDERS))


class CalibrationDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_staging_publishes_role_folders_and_resumes_calibration_frames(self):
        frames = eso_frames()
        manifest = {"id": "e" * 64, "provider": "eso",
                    "files": [{"id": index, "filename": name, "role": role} for index, (role, name, _) in enumerate(frames)]}
        cache = DownloadCache(self.root, manifest, provider="eso")
        dark = manifest["files"][2]
        data = frames[2][2]
        cache.write(dark, data, hashlib.sha256(data).hexdigest())
        self.assertTrue((self.root / (".eso-downloading-" + "e" * 64) / "darks" / dark["filename"]).is_file())
        self.assertTrue((self.root / (".eso-checksums-" + "e" * 64) / f"darks~{dark['filename']}.sha256").is_file())
        resumed = DownloadCache(self.root, manifest, provider="eso")
        self.assertEqual(resumed.written_bytes, len(data))
        self.assertEqual(resumed.read_verified(dark, 10**6), (data, hashlib.sha256(data).hexdigest()))
        with self.assertRaisesRegex(ValueError, "not been downloaded"):
            resumed.publish({})
        for frame, (_, _, content) in zip(manifest["files"], frames):
            resumed.write(frame, content, hashlib.sha256(content).hexdigest())
        resumed.publish({"id": manifest["id"], "files": []})
        dataset = self.root / "dataset"
        self.assertEqual(sorted(path.relative_to(dataset).as_posix() for path in dataset.rglob("*") if path.is_file()),
                         sorted([frame_path("eso", frame) for frame in manifest["files"]] + ["eso-provenance.json"]))
        self.assertEqual({path.name for path in dataset.iterdir() if path.is_dir()}, {"science", "bias", "darks", "flats"})
        self.assertFalse(list(self.root.glob(".eso-*")))

    def test_staging_rejects_unexpected_names_roles_duplicates_and_files(self):
        frames = eso_frames()
        manifest = {"id": "e" * 64, "provider": "eso",
                    "files": [{"id": index, "filename": name, "role": role} for index, (role, name, _) in enumerate(frames)]}
        for files, message in [
            ([{**manifest["files"][0], "filename": "elp0m414-sq31-20241023-0001-e91.fits.fz"}], "filename"),
            ([{**manifest["files"][0], "filename": "../" + manifest["files"][0]["filename"]}], "filename"),
            ([{**manifest["files"][0], "role": "arc"}], "role"),
            ([manifest["files"][0], manifest["files"][0]], "duplicate"),
        ]:
            with self.subTest(files=files), self.assertRaisesRegex(ValueError, message):
                DownloadCache(self.root, {**manifest, "files": files}, provider="eso")
        # Roles are per provider: calibrated archives carry science frames only.
        with self.assertRaisesRegex(ValueError, "role"):
            DownloadCache(self.root, {"id": "a" * 64, "files": [{"id": 1, "filename": "elp0m414-sq31-20241023-0001-e91.fits.fz", "role": "bias"}]})
        DownloadCache(self.root, manifest, provider="eso")
        staging = self.root / (".eso-downloading-" + "e" * 64)
        (staging / "darks" / eso_name(59)).write_bytes(b"not selected")
        with self.assertRaisesRegex(ValueError, "differ from the selected sequence"):
            DownloadCache(self.root, manifest, provider="eso")
        (staging / "darks" / eso_name(59)).unlink()
        (staging / "arcs").mkdir()
        with self.assertRaisesRegex(ValueError, "unexpected files"):
            DownloadCache(self.root, manifest, provider="eso")

    def test_descriptor_lists_every_role_with_a_stable_checksum(self):
        manifest, provenance = import_eso(self.root)
        source = directory_source(self.root, provider="eso")
        self.assertEqual(source["kind"], "eso-directory")
        self.assertEqual([record["path"] for record in source["files"]], [frame_path("eso", frame) for frame in manifest["files"]])
        self.assertEqual([record["role"] for record in source["files"]], [frame["role"] for frame in manifest["files"]])
        self.assertEqual({record["path"].split("/")[0] for record in source["files"]}, {"bias", "darks", "flats", "science"})
        self.assertEqual(source["source_size"], sum(item["bytes"] for item in provenance))
        self.assertEqual(source["source_sha256"], source_checksum((self.root / "eso-source.json").read_bytes(),
                                                                  (self.root / "dataset/eso-provenance.json").read_bytes(), provider="eso"))
        self.assertEqual(directory_source(self.root, provider="eso")["source_sha256"], source["source_sha256"])
        self.assertNotEqual(source["source_sha256"], source_checksum((self.root / "eso-source.json").read_bytes(),
                                                                     (self.root / "dataset/eso-provenance.json").read_bytes(), provider="noirlab"))
        bias = next(index for index, record in enumerate(source["files"]) if record["role"] == "bias")
        path, record = input_file(self.root, bias, source["source_sha256"], provider="eso")
        self.assertEqual(path, self.root / "dataset" / record["path"])
        self.assertTrue(record["path"].startswith("bias/"))
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), record["sha256"])

    def test_provenance_must_agree_on_role_and_path(self):
        _, provenance = import_eso(self.root)
        saved = self.root / "dataset/eso-provenance.json"
        original_bytes = saved.read_bytes()
        for change in [{"role": "flat"}, {"path": "science/" + provenance[0]["filename"]}, {"path": "flats/" + provenance[0]["filename"]}]:
            changed = json.loads(original_bytes)
            changed["files"][0].update(change)
            saved.write_text(json.dumps(changed))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "provenance is invalid"):
                directory_source(self.root, provider="eso")
        saved.write_bytes(original_bytes)
        directory_source(self.root, provider="eso")

    def test_membership_rejects_extra_and_missing_calibration_files(self):
        import_eso(self.root)
        dataset = self.root / "dataset"
        extra = dataset / "darks" / eso_name(59)
        extra.write_bytes(b"extra dark")
        with self.assertRaisesRegex(ValueError, "does not match"):
            directory_source(self.root, provider="eso")
        extra.unlink()
        flat = next((dataset / "flats").iterdir())
        kept = flat.read_bytes()
        flat.unlink()
        with self.assertRaisesRegex(ValueError, "unavailable or changed"):
            directory_source(self.root, provider="eso")
        flat.write_bytes(kept)
        self.assertTrue(directory_members(dataset / "eso-provenance.json", dataset))

    def test_verification_hashes_calibration_frames_in_place(self):
        import_eso(self.root)
        dataset = self.root / "dataset"
        self.assertEqual(archive_dataset(dataset), "eso")
        self.assertFalse(calibrated_dataset(dataset))
        self.assertFalse(directory_members(self.root / "input.zip", dataset), "Only the provenance names a published directory")
        progress = []
        self.assertTrue(directory_members(dataset / "eso-provenance.json", dataset, progress=lambda *step: progress.append(step)))
        self.assertEqual(progress[0], (0, 9))
        self.assertEqual(progress[-1], (9, 9))
        bias = next((dataset / "bias").iterdir())
        data = bytearray(bias.read_bytes())
        data[-1] ^= 1
        bias.write_bytes(bytes(data))
        with self.assertRaisesRegex(ValueError, "ESO frame failed its integrity check"):
            directory_members(dataset / "eso-provenance.json", dataset)

    def test_prefetch_offers_staged_calibration_frames_before_publication(self):
        frames = eso_frames()
        manifest = {"id": "e" * 64, "provider": "eso",
                    "files": [{"id": index, "filename": name, "role": role} for index, (role, name, _) in enumerate(frames)]}
        (self.root / "eso-source.json").write_text(json.dumps(manifest))
        cache = DownloadCache(self.root, manifest, provider="eso")
        flat = manifest["files"][4]
        cache.write(flat, frames[4][2], hashlib.sha256(frames[4][2]).hexdigest())
        partial = status(self.root, "running")
        self.assertEqual(partial["provider"], "eso")
        self.assertEqual(partial["files"], [{"index": 4, "path": "flats/" + flat["filename"], "bytes": len(frames[4][2]),
                                             "sha256": hashlib.sha256(frames[4][2]).hexdigest(), "role": "flat"}])
        path, record = original(self.root, 4, manifest["id"])
        self.assertEqual(path.read_bytes(), frames[4][2])
        self.assertEqual(record["path"], "flats/" + flat["filename"])

    def test_job_paths_follow_the_registry(self):
        import_eso(self.root)
        self.assertEqual(provider_for_root(self.root), "eso")
        self.assertEqual(import_archive(self.root), self.root / "dataset/eso-provenance.json")
        self.assertTrue(staging_directory(".eso-downloading-" + "e" * 64))
        self.assertTrue(staging_directory(".noirlab-checksums-" + "e" * 64))
        self.assertFalse(staging_directory(".eso-downloading-notes"))
        from app.input_retention import MANIFESTS, sources
        self.assertIn("eso-source.json", MANIFESTS)
        for name in (".eso-downloading-" + "f" * 64, ".noirlab-checksums-" + "f" * 64, ".eso-downloading-notes"):
            (self.root / name).mkdir()
        expired = {path.name for path in sources(self.root)}
        self.assertTrue({"dataset", ".eso-downloading-" + "f" * 64, ".noirlab-checksums-" + "f" * 64} <= expired)
        self.assertNotIn(".eso-downloading-notes", expired)
        (self.root / "lco-source.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "more than one archive selection"):
            provider_for_root(self.root)
        legacy = Path(self.temporary.name) / "legacy"
        legacy.mkdir()
        (legacy / "lco-source.json").write_text("{}")
        (legacy / "lco.zip").write_bytes(b"zip")
        self.assertEqual(import_archive(legacy), legacy / "lco.zip")
        self.assertEqual(archive_dataset(legacy / "dataset"), "lco")

    def test_calibration_finds_and_applies_the_archived_bias_dark_and_flat(self):
        import_eso(self.root)
        dataset = self.root / "dataset"
        science = sorted((dataset / "science").iterdir())[0].relative_to(dataset).as_posix()
        reference = {"reference_file": science, "revision": "test"}
        from app.calibration import CalibrationSession, calibration_inventory
        from app.inspector import _calibration_files
        # Science headers are never reopened to look for calibrations.
        with patch("app.calibration._header_kind", side_effect=AssertionError("science header scanned")):
            inventory = calibration_inventory(dataset, reference)
            session = CalibrationSession(dataset)
        self.assertEqual(inventory["counts"], {"bias": 2, "dark": 2, "flat": 2})
        self.assertEqual(len(session.files), 6)
        self.assertEqual({kind: len(files) for kind, files in _calibration_files(dataset).items()}, {"darks": 2, "flats": 2, "biases": 2})
        calibrated, _, report, masters = session.calibrate(reference)
        self.assertEqual(report["applied"], ["bias", "dark", "flat"])
        self.assertTrue(report["full_calibration"])
        self.assertEqual(set(masters), {"bias", "dark-1s", "flat-normalized"})
        # (bias + dark + 2 x flat - bias - dark) / (flat / mean(flat)) = 2 x mean(flat)
        np.testing.assert_allclose(calibrated, 2 * PATTERN.mean(), rtol=1e-9)

    def test_each_frame_reuses_the_nights_masters_with_identical_results(self):
        import_eso(self.root)
        dataset = self.root / "dataset"
        from app import calibration
        frames = [path.relative_to(dataset).as_posix() for path in sorted((dataset / "science").iterdir())]
        shared = calibration.CalibrationSession(dataset)
        built = []
        original = calibration._build_masters
        with patch.object(calibration, "_build_masters", side_effect=lambda *args: built.append(1) or original(*args)):
            results = [shared.calibrate({"reference_file": frame, "revision": "test"}) for frame in frames]
        self.assertEqual(len(built), 1)
        for frame, (pixels, _, report, masters) in zip(frames, results):
            fresh_pixels, _, fresh_report, fresh_masters = calibration.CalibrationSession(dataset).calibrate({"reference_file": frame, "revision": "test"})
            np.testing.assert_array_equal(pixels, fresh_pixels)
            self.assertEqual(json.dumps(report, sort_keys=True, default=str), json.dumps(fresh_report, sort_keys=True, default=str))
            self.assertEqual(set(masters), set(fresh_masters))
            for name in masters:
                np.testing.assert_array_equal(masters[name].data, fresh_masters[name].data)
        # A calibration file whose bytes changed is a different group: its masters are rebuilt.
        bias = sorted((dataset / "bias").iterdir())[0]
        digest = shared.digest
        with (patch.object(calibration, "_build_masters", side_effect=lambda *args: built.append(1) or original(*args)),
              patch.object(shared, "digest", side_effect=lambda file: "changed" if file == bias else digest(file))):
            shared.calibrate({"reference_file": frames[0], "revision": "test"})
        self.assertEqual(len(built), 2)

    def test_inspection_verifies_the_directory_without_extracting_a_zip(self):
        import_eso(self.root)
        from app.inspector import prepare_observation
        with patch("app.inspector._safe_extract", side_effect=AssertionError("ZIP extraction")):
            metadata = prepare_observation(archive=self.root / "dataset/eso-provenance.json", dataset=self.root / "dataset",
                                           output=self.root / "output", observer_code="TEST", build_initialization=False)
        self.assertEqual(metadata.frame_count, 3)
        review = json.loads((self.root / "observation-review.json").read_text())
        self.assertEqual([frame["path"].split("/")[0] for frame in review["frames"]], ["science"] * 3)
        self.assertEqual(review["calibrations"], {"darks": True, "flats": True, "biases": True})


if __name__ == "__main__":
    unittest.main()
