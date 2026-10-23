import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from PIL import Image
from app.local_results import export_bundle, import_bundle, safe_result_path, validate_bundle
from test_report_refit import report_text


class LocalResultTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "local"
        (self.source / "output").mkdir(parents=True)
        (self.source / "dataset").mkdir()
        (self.source / "dataset/private.fits").write_bytes(b"private raw data")
        (self.source / "output/malicious.pkl").write_bytes(b"not a supported result")
        (self.source / "output/AAVSO_WASP12.txt").write_text(report_text())
        Image.new("RGB", (30, 20)).save(self.source / "output/FinalLightCurve_WASP12.png")
        (self.source / "observing-setup.json").write_text(json.dumps({"telescope": "Cecilia", "latitude": 31,
            "longitude": -110, "elevation": 1200, "width": 650, "height": 500, "filter": "V"}))
        (self.source / "inits.json").write_text('{"user_info":{"Directory with FITS files":"/private/computer"}}')
        self.job, self.attempt = str(uuid4()), str(uuid4())
        self.expected = dict(job_id=self.job, attempt=self.attempt, source_sha256="a" * 64, observer_code="TEST")
        self.bundle = self.root / "results.zip"
        self.metadata = {"target": "WASP-12 b", "telescope": "Cecilia", "observed_at": "2026-10-20", "frame_count": 30, "initialization_path": ""}
        self.export()

    def tearDown(self):
        self.temp.cleanup()

    def export(self):
        return export_bundle(self.source, self.bundle, job_id=self.job, attempt=self.attempt,
                             source_sha256="a" * 64, metadata=self.metadata)

    def test_round_trip_excludes_originals_rebuilds_submission_and_preserves_existing_data(self):
        protocol = {'version': 1, 'sampler': 'UltraNest 3.6.5', 'seed': 20261021, 'max_ncalls': 200000}
        (self.source / 'sampling-protocol.json').write_text(json.dumps(protocol))
        digest = self.export()
        self.assertEqual(digest, hashlib.sha256(self.bundle.read_bytes()).hexdigest())
        self.assertEqual(digest, self.export(), "Unchanged results produce an idempotent transfer")
        with zipfile.ZipFile(self.bundle) as archive:
            self.assertNotIn("dataset/private.fits", archive.namelist())
            self.assertNotIn("output/malicious.pkl", archive.namelist())
        destination = self.root / "server"
        (destination / "dataset").mkdir(parents=True)
        (destination / "dataset/existing.fits").write_bytes(b"original")
        with patch.dict(os.environ, {"EXORELAY_MIN_FREE_BYTES": "0"}):
            result = import_bundle(self.bundle, destination, **self.expected)
        self.assertTrue(any(item.kind == "report" for item in result.artifacts))
        self.assertTrue((destination / "submission.zip").is_file())
        self.assertEqual(json.loads((destination / 'sampling-protocol.json').read_text()), protocol)
        self.assertEqual((destination / "dataset/existing.fits").read_bytes(), b"original")
        self.assertNotIn("/private/computer", (destination / "inits.json").read_text())

    def test_foreign_observer_stale_attempt_version_and_checksum_never_publish(self):
        for changes in ({"observer_code": "OTHER"}, {"attempt": str(uuid4())}, {"source_sha256": "b" * 64}):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as staging:
                with self.assertRaises(ValueError):
                    validate_bundle(self.bundle, Path(staging), **{**self.expected, **changes})
        with patch("app.local_results.worker_digest", return_value="0" * 64), tempfile.TemporaryDirectory() as staging:
            with self.assertRaisesRegex(ValueError, "Result version mismatch"):
                validate_bundle(self.bundle, Path(staging), **self.expected)

    def test_path_traversal_links_duplicate_and_unlisted_files_are_rejected(self):
        for name in ["../outside.txt", "/absolute.png", "output/../../outside.txt", "output\\evil.png", "output/evil.pkl", "output/file.png"]:
            self.export()
            with zipfile.ZipFile(self.bundle, "a") as archive:
                info = zipfile.ZipInfo(name)
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(info, "outside")
            with tempfile.TemporaryDirectory() as staging, self.assertRaises(ValueError):
                validate_bundle(self.bundle, Path(staging), **self.expected)
        for name in ("../x.png", "output/../x.png", "output//x.png", "dataset/x.fits", "output/x.py", "output/x.pkl"):
            self.assertFalse(safe_result_path(name))

    def test_tampered_file_and_invalid_plot_leave_saved_results_intact(self):
        destination = self.root / "server"
        (destination / "output").mkdir(parents=True)
        (destination / "output/old.txt").write_text("keep me")
        (self.source / "output/FinalLightCurve_WASP12.png").write_bytes(b"not an image")
        self.export()
        with self.assertRaises((ValueError, OSError)):
            import_bundle(self.bundle, destination, **self.expected)
        self.assertEqual((destination / "output/old.txt").read_text(), "keep me")

    def test_completed_reports_do_not_inherit_refit_sample_or_prior_uncertainty_requirements(self):
        content = report_text()
        content = content.replace('"uncertainty": "0.01"', '"uncertainty": "0"')
        lines = content.splitlines()
        (self.source / "output/AAVSO_WASP12.txt").write_text("\n".join([line for line in lines if line.startswith("#")] + [line for line in lines if not line.startswith("#")][:3]))
        self.export()
        with tempfile.TemporaryDirectory() as staging:
            validate_bundle(self.bundle, Path(staging), **self.expected)

    def test_invalid_local_result_returns_a_validation_error_without_replacing_saved_results(self):
        from fastapi.testclient import TestClient
        from app import main
        from app.store import JobStore
        (self.source / "output/FinalLightCurve_WASP12.png").write_bytes(b"not an image")
        self.export()
        data = self.root / "data"
        work = self.root / "work"
        archive = data / self.job / f"local-{self.attempt}.zip"
        archive.parent.mkdir(parents=True)
        archive.write_bytes(self.bundle.read_bytes())
        previous = work / self.job / "output/old.txt"
        previous.parent.mkdir(parents=True)
        previous.write_text("keep me")
        with patch.dict(os.environ, {"EXORELAY_DATA_ROOT": str(data), "EXORELAY_WORK_ROOT": str(work),
                                     "EXORELAY_MIN_FREE_BYTES": "0", "EXORELAY_WORKER_TOKEN": "test-only-token"}):
            with patch.object(main, "store", JobStore()), TestClient(main.app) as client:
                response = client.post(f"/jobs/{self.job}/import-local", headers={"Authorization": "Bearer test-only-token"},
                    json={"archive_path": f"{self.job}/local-{self.attempt}.zip", "attempt": self.attempt,
                          "source_sha256": "a" * 64, "observer_code": "TEST"})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(previous.read_text(), "keep me")


if __name__ == "__main__":
    unittest.main()
