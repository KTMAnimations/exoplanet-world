import hashlib
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import numpy as np
from app.executions import ReductionCancelled
from app.exotic_catalog_cache import COLUMNS
from app.filter_refit import prepare_filter_refit, review_filter_refit, run_filter_refit, restore_filter_refit_field
from app.models import ObservationMetadata, QualityMetrics, ReductionResult
from app.report_refit import parse_report
from app.runner import _create_submission_package
from test_report_refit import report_text


class FilterRefitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        output = self.root / "output"
        output.mkdir()
        self.report = output / "AAVSO_fixture.txt"
        self.report.write_text(report_text(**{"FILTER-XC": json.dumps({"fwhm": [{"value": "589.0", "units": "nm"}, {"value": "589.3", "units": "nm"}]})}))
        (output / "FinalLightCurve_fixture.png").write_bytes(b"old plot")
        (output / "FOV_fixtureLinearStretch.png").write_bytes(b"unchanged star field")
        (self.root / "submission.zip").write_bytes(b"old package")
        (self.root / "inits.json").write_text(json.dumps({"user_info": {"AAVSO Observer Code (blank if none)": "TEST", "Observing Notes": "Public LCO data"}, "planetary_parameters": {"Planet Name": "WASP-12 b"}, "optional_info": {}}))
        (self.root / "reduction-selection.json").write_text(json.dumps({"target": [514, 166], "filter_min_nm": 589., "filter_max_nm": 589.3}))
        row = dict.fromkeys(COLUMNS, 1.)
        row.update(pl_name="WASP-12 b", hostname="WASP-12", tran_flag=1, pl_pubdate="2024-08", pl_orbper=2., pl_tranmid=2459000.,
                   pl_ratdor=8., pl_orbincl=89., ra=95., dec=30., st_teff=6000., pl_orbeccen=0., st_logg=4.3)
        (self.root / "nasa-parameters.json").write_text(json.dumps({"rows": [row]}))
        self.setup = {"lco": {"ORIGIN": "LCOGT", "SITEID": "ogg", "TELID": "2m0a", "INSTRUME": "ep02", "FILTER": "Na_D"}}
        self.export = patch("app.filter_refit.refresh_lco_setup", return_value=self.setup)
        self.export.start(); self.addCleanup(self.export.stop)
        self.metadata = ObservationMetadata(target="WASP-12 b", telescope="LCO OGG 2m0a", observed_at="2020-05-30", frame_count=31, initialization_path=str(self.root / "inits.json"))
        self.revision = parse_report(self.report)["revision"]

    def snapshot(self):
        return {name: (self.root / name).read_bytes() for name in ("output/AAVSO_fixture.txt", "output/FinalLightCurve_fixture.png", "submission.zip", "inits.json", "reduction-selection.json")}

    def fitted(self, workspace, metadata, is_refit, _progress, _cancelled, **kwargs):
        self.assertTrue(is_refit)
        initialization = json.loads(Path(metadata.initialization_path).read_text())
        self.assertEqual(initialization["optional_info"]["Filter Minimum Wavelength (nm)"], 586.)
        #uses raw differential flux from report
        np.testing.assert_array_equal(np.loadtxt(workspace / "input.txt", delimiter=","), parse_report(self.report)["rows"])
        report = workspace / "output/AAVSO_fixture.txt"
        text = self.report.read_text().replace('"589.0"', '"586.0"').replace('"589.3"', '"592.2"')
        report.write_text(text)
        (workspace / "output/FinalLightCurve_fixture.png").write_bytes(b"new plot")
        _create_submission_package(workspace / "output")
        return ReductionResult(metadata=metadata, artifacts=[], quality=QualityMetrics(radius_ratio=.16))

    def test_filter_refit_cannot_reuse_a_failed_alignment(self):
        before = self.snapshot()
        time = parse_report(self.report)["rows"][2][0]
        (self.report.parent / "PlateStatus_fixture.csv").write_text(
            f"# filename,time,alignment_error\nframe3,{time},True\n")
        with self.assertRaisesRegex(ValueError, "1 measurement from images that failed to align"):
            prepare_filter_refit(self.root, "TEST", self.revision)
        self.assertEqual(before, self.snapshot())
        self.assertFalse((self.root / "filter-refits").exists())

    def test_preparation_keeps_original_priors_and_every_measurement_without_network(self):
        before = self.snapshot()
        with patch("requests.get", side_effect=AssertionError("No catalog lookup")):
            workspace, initialization, review = prepare_filter_refit(self.root, "TEST", self.revision)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(review["bounds"], [586., 592.2])
        self.assertEqual(initialization["planetary_parameters"]["Star Effective Temperature (K)"], 6000.)
        self.assertEqual(initialization["planetary_parameters"]["Published Mid-Transit Time (BJD-UTC)"], 2459000.)
        self.assertEqual(initialization["user_info"]["Filter Name (aavso.org/filters)"], "Custom")
        manifest = json.loads((workspace / "manifest.json").read_text())
        self.assertEqual(manifest["original_report_sha256"], hashlib.sha256(self.report.read_bytes()).hexdigest())

    def test_success_replaces_only_validated_results_and_preserves_original_report_and_fov(self):
        before = self.snapshot()
        with patch("app.filter_refit.run_initialized", side_effect=self.fitted):
            result = run_filter_refit(self.root, "TEST", self.revision, self.metadata, lambda *_: None)
        self.assertEqual(parse_report(self.report)["filter_min_nm"], 586.)
        self.assertEqual(result.metadata.frame_count, 31)
        self.assertEqual((self.root / "output/FOV_fixtureLinearStretch.png").read_bytes(), b"unchanged star field")
        old = next((self.root / "previous-attempts").iterdir())
        self.assertEqual((old / "output/AAVSO_fixture.txt").read_bytes(), before["output/AAVSO_fixture.txt"])
        self.assertEqual((old / "inits.json").read_bytes(), before["inits.json"])
        self.assertTrue(all(not artifact.path.startswith("filter-refits/") for artifact in result.artifacts))
        self.assertFalse(review_filter_refit(self.root, "TEST")["required"])

    def test_native_temp_field_images_remain_available_and_are_included_in_package(self):
        import zipfile
        (self.root / "output/FOV_fixtureLinearStretch.png").unlink()
        temp = self.root / "output/temp"
        temp.mkdir()
        name = "FOV_fixture_LinearStretch.png"
        (temp / name).write_bytes(b"native field image")
        (temp / name.replace(".png", ".pdf")).write_bytes(b"native field PDF")
        with patch("app.filter_refit.run_initialized", side_effect=self.fitted):
            result = run_filter_refit(self.root, "TEST", self.revision, self.metadata, lambda *_: None)
        self.assertEqual((temp / name).read_bytes(), b"native field image")
        self.assertEqual((temp / name.replace(".png", ".pdf")).read_bytes(), b"native field PDF")
        self.assertIn("output/temp/" + name, [artifact.path for artifact in result.artifacts])
        with zipfile.ZipFile(self.root / "submission.zip") as package:
            self.assertIn(name, package.namelist())

    def test_completed_refit_recovers_missing_native_field_from_verified_original(self):
        import zipfile
        (self.root / "output/FOV_fixtureLinearStretch.png").unlink()
        temp = self.root / "output/temp"
        temp.mkdir()
        name = "FOV_fixture_LinearStretch.png"
        (temp / name).write_bytes(b"native field image")
        with patch("app.filter_refit.run_initialized", side_effect=self.fitted):
            run_filter_refit(self.root, "TEST", self.revision, self.metadata, lambda *_: None)
        (temp / name).unlink()
        before = self.report.read_bytes()
        self.assertTrue(restore_filter_refit_field(self.root))
        self.assertEqual(self.report.read_bytes(), before)
        self.assertEqual((temp / name).read_bytes(), b"native field image")
        with zipfile.ZipFile(self.root / "submission.zip") as package:
            self.assertTrue(any(package.read(path) == b"native field image" for path in package.namelist()))
        self.assertFalse(restore_filter_refit_field(self.root))

    def test_field_recovery_rejects_unverified_preserved_report(self):
        with patch("app.filter_refit.run_initialized", side_effect=self.fitted):
            run_filter_refit(self.root, "TEST", self.revision, self.metadata, lambda *_: None)
        (self.root / "output/FOV_fixtureLinearStretch.png").unlink()
        original = next((self.root / "previous-attempts").glob("*/output/AAVSO_*.txt"))
        original.write_text(original.read_text() + "\n#changed\n")
        self.assertFalse(restore_filter_refit_field(self.root))

    def test_failed_native_fit_keeps_completed_result(self):
        before = self.snapshot()
        with patch("app.filter_refit.run_initialized", side_effect=RuntimeError("Failed fit")):
            with self.assertRaisesRegex(RuntimeError, "Failed fit"):
                run_filter_refit(self.root, "TEST", self.revision, self.metadata, lambda *_: None)
        self.assertEqual(before, self.snapshot())

    def test_wrong_fitted_filter_or_observer_never_replaces_the_original(self):
        before = self.snapshot()
        for old, new in (('"586.0"', '"589.0"'), ('#OBSCODE=TEST', '#OBSCODE=OTHER')):
            def incorrect(*args, **kwargs):
                result = self.fitted(*args, **kwargs)
                report = args[0] / "output/AAVSO_fixture.txt"
                report.write_text(report.read_text().replace(old, new))
                return result
            with patch("app.filter_refit.run_initialized", side_effect=incorrect), self.assertRaises(ValueError):
                run_filter_refit(self.root, "TEST", self.revision, self.metadata, lambda *_: None)
            self.assertEqual(before, self.snapshot())
    def test_cancelled_fit_keeps_completed_result(self):
        before = self.snapshot()
        cancelled = Event()
        def complete(*args, **kwargs):
            result = self.fitted(*args, **kwargs)
            cancelled.set()
            return result
        with patch("app.filter_refit.run_initialized", side_effect=complete):
            with self.assertRaises(ReductionCancelled):
                run_filter_refit(self.root, "TEST", self.revision, self.metadata, lambda *_: None, cancelled)
        self.assertEqual(before, self.snapshot())

    def test_publish_error_restores_old_results_and_settings(self):
        before = self.snapshot()
        original_rename = Path.rename
        def rename(path, target):
            if path.name == "submission.zip" and "filter-refits" in path.parts:
                raise OSError("Publish failed")
            return original_rename(path, target)
        with patch("app.filter_refit.run_initialized", side_effect=self.fitted), patch.object(Path, "rename", rename):
            with self.assertRaisesRegex(OSError, "Publish failed"):
                run_filter_refit(self.root, "TEST", self.revision, self.metadata, lambda *_: None)
        self.assertEqual(before, self.snapshot())

    def test_foreign_observer_stale_revision_and_wrong_planet_snapshot_are_rejected(self):
        for observer, revision in (("OTHER", self.revision), ("TEST", "a" * 64)):
            with self.assertRaises(ValueError):
                prepare_filter_refit(self.root, observer, revision)
        data = json.loads((self.root / "nasa-parameters.json").read_text())
        data["rows"][0]["pl_name"] = "TrES-3 b"
        (self.root / "nasa-parameters.json").write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "snapshot"):
            prepare_filter_refit(self.root, "TEST", self.revision)


if __name__ == "__main__":
    unittest.main()
