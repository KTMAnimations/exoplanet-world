import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
from astropy.io import fits
from app.observing_setup import lco_metadata, muscat_bandpass, refresh_lco_setup
from app.observation_settings import settings_from_header


def header():
    return fits.Header({"ORIGIN": "LCOGT", "SITEID": "ogg", "TELID": "2m0a", "INSTRUME": "ep02",
                        "FILTER": "Na_D", "PIXSCALE": .267, "CCDSUM": "1 1", "GAIN": 1., "RDNOISE": 12.,
                        "CCDXPIXE": 2048., "CCDYPIXE": 2048.})


class ObservingSetupTests(unittest.TestCase):
    def test_worker_and_submission_package_the_same_verified_instrument_catalog(self):
        services = Path(__file__).resolve().parents[2]
        self.assertEqual(json.loads((services / "worker/app/lco-instruments.json").read_text()),
                         json.loads((services / "submission/app/lco-instruments.json").read_text()))

    def test_exports_original_identity_without_bogus_pixel_pitch_fields(self):
        exported = lco_metadata(header())
        self.assertEqual(exported["instrument"], "lco")
        self.assertEqual(exported["lco"]["INSTRUME"], "ep02")
        self.assertNotIn("CCDXPIXE", exported["lco"])
        self.assertEqual(lco_metadata(fits.Header({"TELESCOP": "Cecilia"})), {})

    def test_narrowband_autofill_requires_documented_site_camera_and_filter_together(self):
        h = header()
        self.assertEqual(muscat_bandpass(h), (586., 592.2))
        settings, sources, _ = settings_from_header(h)
        self.assertEqual((settings["filter_min_nm"], settings["filter_max_nm"]), (586., 592.2))
        self.assertEqual(sources["filter_min_nm"]["kind"], "assumed")
        self.assertIn("MuSCAT4_Release_Notes", sources["filter_min_nm"]["url"])
        for change in ({"SITEID": "elp"}, {"INSTRUME": "ep04"}, {"ORIGIN": "OTHER"}, {"FILTER": "unknown"}, {"TELID": "1m0a"}):
            other = h.copy()
            other.update(change)
            self.assertIsNone(muscat_bandpass(other))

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
