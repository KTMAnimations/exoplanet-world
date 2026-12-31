import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
from astropy.io import fits
from app.observing_setup import lco_metadata, refresh_lco_setup
from app.observation_settings import settings_from_header, SETTINGS_VERSION


def header():
    return fits.Header({"ORIGIN": "LCOGT", "SITEID": "ogg", "TELID": "2m0a", "INSTRUME": "ep02",
                        "FILTER": "Na_D", "PIXSCALE": .267, "CCDSUM": "1 1", "GAIN": 1., "RDNOISE": 12.,
                        "CCDXPIXE": 2048., "CCDYPIXE": 2048.})


class ObservingSetupTests(unittest.TestCase):
    def test_worker_and_submission_package_the_same_verified_instrument_catalog(self):
        services = Path(__file__).resolve().parents[2]
        self.assertEqual(json.loads((services / "worker/app/lco-instruments.json").read_text()),
                         json.loads((services / "submission/app/lco-instruments.json").read_text()))
        self.assertEqual((services / "worker/app/lco_equipment.py").read_bytes(),
                         (services / "submission/app/lco_equipment.py").read_bytes())

    def test_exports_original_identity_without_bogus_pixel_pitch_fields(self):
        exported = lco_metadata(header())
        self.assertEqual(exported["instrument"], "lco")
        self.assertEqual(exported["lco"]["INSTRUME"], "ep02")
        self.assertNotIn("CCDXPIXE", exported["lco"])
        self.assertEqual(lco_metadata(fits.Header({"TELESCOP": "Cecilia"})), {})

    def test_cached_review_reads_verified_noirlab_layout_without_changing_frames(self):
        from app.inspector import refresh_review_settings
        with tempfile.TemporaryDirectory() as directory:
            dataset = Path(directory) / "dataset"
            setup = dataset.parent / "observing-setup.json"
            review = {"settings_version": SETTINGS_VERSION, "target_metadata": [], "frames": []}
            for instrument, layout in (("soi", "soi-567"), ("soi", "other"), ("other", "soi-567")):
                header = {"DTTELESC": "soar", "DTINSTRU": instrument, "NLLAYOUT": layout}
                setup.write_text(json.dumps({"instrument": "noirlab", "noirlab": header}))
                refreshed = refresh_review_settings(dataset, review)
                expected = "soi-567" if instrument == "soi" and layout == "soi-567" else None
                self.assertEqual(refreshed.get("noirlab_layout"), expected)
                self.assertIs(refreshed["frames"], review["frames"])
                self.assertNotIn("noirlab_layout", review)

    def test_narrowband_autofill_requires_documented_site_camera_and_filter_together(self):
        h = header()
        settings, sources, _ = settings_from_header(h)
        self.assertEqual((settings["filter_min_nm"], settings["filter_max_nm"]), (586., 592.2))
        self.assertEqual(sources["filter_min_nm"]["kind"], "assumed")
        self.assertIn("MuSCAT4_Release_Notes", sources["filter_min_nm"]["url"])

    def test_cached_review_receives_documented_filter_bounds_without_writing_runtime_files(self):
        from app.inspector import refresh_review_settings
        with tempfile.TemporaryDirectory() as directory:
            dataset = Path(directory)
            fits.writeto(dataset / "original.fits", np.zeros((2, 2)), header())
            original = (dataset / "original.fits").read_bytes()
            review = {"settings_version": 2, "frames": [{"path": "original.fits", "error": None}],
                      "settings": {"filter_name": "Na_D", "filter_min_nm": None, "filter_max_nm": None}}
            refreshed = refresh_review_settings(dataset, review)
            self.assertEqual((refreshed["settings"]["filter_min_nm"], refreshed["settings"]["filter_max_nm"]), (586., 592.2))
            self.assertEqual(refreshed["settings_version"], SETTINGS_VERSION)
            self.assertIsNone(review["settings"]["filter_min_nm"])
            self.assertEqual((dataset / "original.fits").read_bytes(), original)

    def test_existing_v_review_refreshes_to_a_standard_filter_without_reinspection(self):
        from app.inspector import refresh_review_settings
        with tempfile.TemporaryDirectory() as directory:
            dataset = Path(directory)
            h = header()
            h["FILTER"] = "V"
            h["INSTRUME"] = "sq30"
            h["TELID"] = "0m4c"
            fits.writeto(dataset / "original.fits", np.zeros((2, 2)), h)
            review = {"settings_version": 3, "frames": [{"path": "original.fits", "error": None}],
                      "settings": {"filter_name": "V", "filter_min_nm": None, "filter_max_nm": None}}
            refreshed = refresh_review_settings(dataset, review)
            self.assertEqual(refreshed["settings"]["filter_name"], "Johnson V")
            self.assertEqual((refreshed["settings"]["filter_min_nm"], refreshed["settings"]["filter_max_nm"]), (502.8, 586.8))
            self.assertEqual(review["settings"]["filter_name"], "V")

    def test_saved_instrument_identity_survives_submitted_input_cleanup(self):
        from app.storage import mark_submitted, cleanup_generated
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job = root / "00000000-0000-0000-0000-000000000001"
            (job / "dataset").mkdir(parents=True)
            fits.writeto(job / "dataset/original.fits", np.zeros((2, 2)), header())
            (job / "observing-setup.json").write_text(json.dumps({"telescope": "LCO OGG 2m0a"}))
            (job / "reduction-selection.json").write_text(json.dumps({"staged_frames": [{"source": "original.fits"}]}))
            before = refresh_lco_setup(job)
            mark_submitted(job, "https://apps.aavso.org/exosite/g/123")
            cleanup_generated(root, {job.name: "succeeded"})
            self.assertFalse((job / "dataset/original.fits").exists())
            self.assertEqual(refresh_lco_setup(job), before)

    def test_existing_result_backfill_uses_first_retained_original_and_preserves_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "dataset"
            dataset.mkdir()
            fits.writeto(dataset / "original.fits", np.zeros((2, 2)), header())
            setup = {"instrument": None, "telescope": "LCO OGG 2m0a", "latitude": 20.7069, "filter": "Na_D"}
            (root / "observing-setup.json").write_text(json.dumps(setup))
            (root / "reduction-selection.json").write_text(json.dumps({"staged_frames": [{"source": "original.fits"}]}))
            report = root / "report.txt"
            report.write_text("Original scientific output\n")
            before = (dataset / "original.fits").read_bytes(), report.read_bytes()
            refreshed = refresh_lco_setup(root)
            self.assertEqual(refreshed["instrument"], "lco")
            self.assertEqual(refreshed["latitude"], 20.7069)
            self.assertEqual(refreshed["lco"]["INSTRUME"], "ep02")
            self.assertEqual(before, ((dataset / "original.fits").read_bytes(), report.read_bytes()))
            selection = root / "reduction-selection.json"
            selection.write_text(json.dumps({"staged_frames": [{"source": "../../outside.fits"}]}))
            with self.assertRaises(ValueError):
                refresh_lco_setup(root)


if __name__ == "__main__":
    unittest.main()
