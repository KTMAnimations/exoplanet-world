"""Operator index installer checks; these never need root or real sky catalogs."""
import contextlib
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[3] / "scripts/install-local-astrometry.py"
SPEC = importlib.util.spec_from_file_location("install_local_astrometry", SCRIPT)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class LocalAstrometryInstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="astrometry-install-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        self.manifest = self.source / "SHA256SUMS"
        # Valid minimal FITS primary HDU, with no image or catalog data. The
        # installer checks packaging/hashes; scientific validation is separate.
        cards = ["SIMPLE  =                    T", "BITPIX  =                    8",
                 "NAXIS   =                    0", "END"]
        self.content = b"".join(card.encode().ljust(80) for card in cards).ljust(2880)
        self.digest = hashlib.sha256(self.content).hexdigest()
        self.index = self.source / "index-4208.fits"
        self.index.write_bytes(self.content)
        self.manifest.write_text(f"{self.digest}  {self.index.name}\n")

    @contextlib.contextmanager
    def arm64_operator(self):
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(installer.os, "geteuid", return_value=0))
            stack.enter_context(patch.object(installer.platform, "system", return_value="Linux"))
            stack.enter_context(patch.object(installer.platform, "machine", return_value="aarch64"))
            stack.enter_context(patch.object(installer.shutil, "disk_usage", return_value=SimpleNamespace(free=8 * 1024**3)))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            yield

    def test_explicit_scales_require_every_sky_tile(self):
        self.assertEqual(installer.index_names([4200]), {f"index-4200-{tile:02d}.fits" for tile in range(48)})
        self.assertEqual(installer.index_names([4205]), {f"index-4205-{tile:02d}.fits" for tile in range(12)})
        self.assertEqual(installer.index_names([4208, 4208, 4219]), {"index-4208.fits", "index-4219.fits"})
        for scale in (4106, 4120, 4199, 4220, 5199, 5207):
            with self.subTest(scale=scale), self.assertRaisesRegex(ValueError, "Supported scales"):
                installer.index_names([scale])
        self.manifest.write_text(f"{self.digest}  index-4205-00.fits\n")
        with self.assertRaisesRegex(ValueError, "Incomplete all-sky.*missing 11 files"):
            installer.validate(self.source, self.manifest, [4205])
        names = sorted(installer.index_names([4205]))
        for name in names:
            (self.source / name).write_bytes(self.content)
        self.manifest.write_text("".join(f"{self.digest}  {name}\n" for name in names))
        selected, size = installer.validate(self.source, self.manifest, [4205])
        self.assertEqual(set(selected), set(names))
        self.assertEqual(size, len(names) * 2880)

    def test_recommended_series_use_exact_all_sky_counts_at_every_scale(self):
        for scale in range(5200, 5207):
            with self.subTest(scale=scale):
                self.assertEqual(installer.index_names([scale]),
                                 {f"index-{scale}-{tile:02d}.fits" for tile in range(48)})
        for scale in range(4107, 4120):
            with self.subTest(scale=scale):
                self.assertEqual(installer.index_names([scale]), {f"index-{scale}.fits"})
        # Twelve tiles suffice for legacy 4205, but never for Gaia/Tycho 5205.
        twelve = sorted(installer.index_names([5205]))[:12]
        self.manifest.write_text("".join(f"{self.digest}  {name}\n" for name in twelve))
        with self.assertRaisesRegex(ValueError, "Incomplete all-sky.*missing 36 files"):
            installer.validate(self.source, self.manifest, [5205])

    def test_mixed_recommended_set_validates_and_installs_all_198_files(self):
        scales = [5203, 5204, 5205, 5206, 4107, 4108, 4109, 4110, 4111, 4112]
        names = sorted(installer.index_names(scales))
        self.assertEqual(len(names), 198)
        for name in names:
            (self.source / name).write_bytes(self.content)
        self.manifest.write_text("".join(f"{self.digest}  {name}\n" for name in names))
        selected, size = installer.validate(self.source, self.manifest, scales)
        self.assertEqual(set(selected), set(names))
        self.assertEqual(size, 198 * 2880)
        destination = self.root / "mixed-data"
        with self.arm64_operator():
            installer.install(self.source, destination, selected, size, scales)
        record = json.loads((destination / "INSTALLATION.json").read_text())
        self.assertEqual(record["series"], "4100+5200")
        self.assertEqual(record["scales"], sorted(scales))
        self.assertEqual(record["sha256"], selected)
        self.assertEqual({path.name for path in destination.glob("index-*.fits")}, set(names))

    def test_manifest_rejects_paths_and_duplicate_names(self):
        for name in ("../index-4208.fits", "/index-4208.fits", "sub/index-4208.fits"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "without paths"):
                self.manifest.write_text(f"{self.digest}  {name}\n")
                installer.checksums(self.manifest)
        self.manifest.write_text(f"{self.digest}  {self.index.name}\n" * 2)
        with self.assertRaisesRegex(ValueError, "unique"):
            installer.checksums(self.manifest)

    def test_hash_and_fits_checks_reject_corruption(self):
        self.index.write_bytes(self.content[:-1] + b"x")
        with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            installer.validate(self.source, self.manifest, [4208])
        for invalid in (self.content[:-1], b"not FITS".ljust(2880)):
            with self.subTest(length=len(invalid)), self.assertRaisesRegex(ValueError, "complete FITS"):
                self.index.write_bytes(invalid)
                installer.validate(self.source, self.manifest, [4208])

    def test_symlinked_and_missing_sources_are_rejected(self):
        self.index.unlink()
        with self.assertRaisesRegex(ValueError, "regular file"):
            installer.validate(self.source, self.manifest, [4208])
        backing = self.root / "backing.fits"
        backing.write_bytes(self.content)
        self.index.symlink_to(backing)
        with self.assertRaisesRegex(ValueError, "not a symlink"):
            installer.validate(self.source, self.manifest, [4208])

    def test_default_command_only_validates_without_writing_destination(self):
        destination = self.root / "not-created" / "data"
        arguments = [str(SCRIPT), "--source", str(self.source), "--sha256", str(self.manifest),
                     "--scales", "4208", "--destination", str(destination)]
        with patch("sys.argv", arguments), contextlib.redirect_stdout(io.StringIO()):
            installer.main()
        self.assertFalse(destination.parent.exists())
        self.assertEqual(self.index.read_bytes(), self.content)

    def test_install_records_hashes_permissions_and_refuses_overwrite(self):
        selected, size = installer.validate(self.source, self.manifest, [4208])
        destination = self.root / "installed" / "data"
        with self.arm64_operator():
            installer.install(self.source, destination, selected, size, [4208])
            with self.assertRaisesRegex(ValueError, "already exists"):
                installer.install(self.source, destination, selected, size, [4208])
        installed = destination / self.index.name
        self.assertEqual(installed.read_bytes(), self.content)
        self.assertEqual(installed.stat().st_mode & 0o777, 0o644)
        self.assertEqual(destination.stat().st_mode & 0o777, 0o755)
        record = json.loads((destination / "INSTALLATION.json").read_text())
        self.assertEqual(record, {"series": "4200", "scales": [4208], "sha256": selected})
        self.assertEqual(self.index.read_bytes(), self.content)

    def test_source_changed_after_validation_never_publishes_partial_install(self):
        selected, size = installer.validate(self.source, self.manifest, [4208])
        self.index.write_bytes(self.content[:-1] + b"x")
        destination = self.root / "failed" / "data"
        with self.arm64_operator(), self.assertRaisesRegex(ValueError, "Copied index failed"):
            installer.install(self.source, destination, selected, size, [4208])
        self.assertFalse(destination.exists())
        self.assertEqual(list(destination.parent.iterdir()), [])

    def test_install_requires_operator_arm64_and_safe_destination(self):
        selected, size = installer.validate(self.source, self.manifest, [4208])
        with patch.object(installer.os, "geteuid", return_value=1), self.assertRaisesRegex(ValueError, "root on ARM64 Linux"):
            installer.install(self.source, self.root / "data", selected, size, [4208])
        parent_link = self.root / "linked-parent"
        parent_link.symlink_to(self.source, target_is_directory=True)
        with self.arm64_operator():
            for destination in (Path("relative/data"), parent_link / "data"):
                with self.subTest(destination=str(destination)), self.assertRaisesRegex(ValueError, "absolute path with no symlink"):
                    installer.install(self.source, destination, selected, size, [4208])


if __name__ == "__main__":
    unittest.main()
