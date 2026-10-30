import json
import hashlib
import io
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np
from astropy.io import fits
from app.calibration import _calibrate_stored
from app.exposure_timing import exposure_midpoint
from app.liverpool_metadata import (RISE_KG5_BOUNDS, RISE_VR_BOUNDS, RISE_VR_SHA256, filter_profile, validate_header,
                                    validate_selection, metadata, equipment_from_metadata, listing_filter_error)
from app.observation_settings import settings_from_header

FIXTURES = Path(__file__).with_name("fixtures")
HEADER = json.loads((FIXTURES / "rise-2013-header.json").read_text())["header"]


class RiseTests(unittest.TestCase):
    def test_current_passband_comes_from_the_observatory_system_response(self):
        data = (FIXTURES / "rise_vr_ccd_combined.txt").read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), RISE_VR_SHA256)
        wavelength, response = np.loadtxt(io.BytesIO(data)).T
        half = response.max() / 2
        first, last = np.flatnonzero(response >= half)[[0, -1]]
        lower = np.interp(half, response[first-1:first+1], wavelength[first-1:first+1])
        upper = np.interp(half, response[last:last+2][::-1], wavelength[last:last+2][::-1])
        np.testing.assert_allclose(RISE_VR_BOUNDS, [lower, upper], atol=.0005, rtol=0)

    def test_published_and_recent_headers_resolve_the_legacy_label_by_era(self):
        for filename in ("rise-2021-published-header.json", "rise-2025-header.json"):
            header = fits.Header(json.loads((FIXTURES / filename).read_text())["header"])
            original = header.tostring()
            validate_header(header)
            settings, sources, instrument = settings_from_header(header)
            self.assertEqual(instrument, "liverpool")
            self.assertEqual(settings["filter_name"], "Liverpool RISE V+R")
            self.assertEqual([settings["filter_min_nm"], settings["filter_max_nm"]], list(RISE_VR_BOUNDS))
            self.assertIn("rise_vr_ccd_combined.txt", sources["filter_min_nm"]["url"])
            self.assertEqual(sources["filter_min_nm"]["kind"], "assumed")
            validate_selection(header, SimpleNamespace(**settings))
            with self.assertRaisesRegex(ValueError, "wavelength"):
                validate_selection(header, SimpleNamespace(**{**settings, "filter_max_nm": RISE_KG5_BOUNDS[1]}))
            saved = metadata(header)
            self.assertEqual(saved["liverpool"]["FILTER1"], "og515+kg5")
            equipment = equipment_from_metadata({**saved, **settings})
            self.assertEqual(equipment["equipment_name"], "Liverpool RISE V+R 2x2")
            self.assertEqual(equipment["filters"], "V+R")
            self.assertIn("Archive filter: og515+kg5", equipment["extra_comments"])
            self.assertEqual(header.tostring(), original)
            self.assertEqual(filter_profile({**header, "FILTER1": "og515+kg3"})["bounds_nm"], list(RISE_VR_BOUNDS))

    def test_original_kg5_passband_from_manufacturer_reference_tables(self):
        reference = json.loads((FIXTURES / "rise-kg5-response.json").read_text())
        wavelength = np.array(reference["wavelength_nm"])
        transmission = np.array(reference["og515_3mm"]) * reference["kg5_2mm"]
        half = transmission.max() / 2
        inside = np.flatnonzero(transmission >= half)
        first, last = inside[0], inside[-1]
        lower = np.interp(half, transmission[first-1:first+1], wavelength[first-1:first+1])
        upper = np.interp(half, transmission[last:last+2][::-1], wavelength[last:last+2][::-1])
        np.testing.assert_allclose(RISE_KG5_BOUNDS, [lower, upper], atol=.0005, rtol=0)
        self.assertNotAlmostEqual(RISE_KG5_BOUNDS[1], 706.450, places=1)  # Newer KG3 curve is distinct.

    def test_real_rise_header_populates_custom_filter_site_and_original_hardware(self):
        header = fits.Header(HEADER)
        validate_header(header)
        settings, sources, instrument = settings_from_header(header)
        self.assertEqual(instrument, "liverpool")
        self.assertEqual(settings["filter_name"], "Liverpool RISE OG515+KG5")
        self.assertEqual([settings["filter_min_nm"], settings["filter_max_nm"]], list(RISE_KG5_BOUNDS))
        self.assertIn("schott.com", sources["filter_min_nm"]["url"])
        self.assertEqual(sources["filter_min_nm"]["kind"], "assumed")
        validate_selection(header, SimpleNamespace(**settings))
        setup = equipment_from_metadata({**metadata(header), **settings})
        self.assertEqual(setup["camera"], "RISE Andor / e2v CCD47-20")
        self.assertEqual((setup["gain"], setup["readout_noise"], setup["pixel_width"]), ("2.3", "10.0", "13"))
        timing = exposure_midpoint(header)
        self.assertEqual(timing.time.utc.isot, "2013-08-31T02:04:33.670")
        self.assertEqual(header["EXPTIME"], 3.)
        pixels = np.array([[0., -5.125, 2.**40, np.nan]], dtype=np.float64)
        result, review, masters = _calibrate_stored(None, pixels.copy(), header, {"warnings": []}, None)
        self.assertEqual(result.tobytes(), pixels.tobytes())
        self.assertEqual(review["applied"], [])
        self.assertIn("dark", review["existing_steps"])
        self.assertFalse(masters)

    def test_unverified_eras_dark_correction_geometry_and_timing_are_blocked(self):
        for changed in [{"DATE-OBS": "2018-04-19T01:00:00", "FILTER1": "IR720"},
                        {"DATE-OBS": "2021-12-28T04:48:46.710", "FILTER1": "IR720"}, {"DATE-OBS": "2017-07-26T00:00:00"},
                        {"FILTER1": "og515+kg3"}, {"FILTER2": "clear"}, {"L1STATDA": 0}, {"L1STATDM": 0},
                        {"NAXIS1": 512}, {"CCDXBIN": 1}, {"DETECTOR": "unknown"},
                        {"NTPERROR": None}, {"NTPERROR": float("nan")}, {"EXPTIME": .1}]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                validate_header({**HEADER, **changed})
        self.assertIsNone(listing_filter_error("RISE", "og515+kg5", "2013-08-30"))
        self.assertIn("I+Z", listing_filter_error("RISE", "IR720", "2018-04-18"))
        for band in ("og515+kg3", "og515+kg5"):
            self.assertIsNone(listing_filter_error("RISE", band, "2021-12-27"))
            self.assertIsNone(listing_filter_error("RISE", band, "2020-01-14"))
            self.assertIsNotNone(listing_filter_error("RISE", band, "2020-01-13"))
        for band in ("IR720", "unknown", "clear", "og515"):
            self.assertEqual(listing_filter_error("RISE", band, "2021-12-27"),
                             "This RISE filter configuration is not verified yet.")
        self.assertEqual(filter_profile({**HEADER, "DATE-OBS": "2021-12-28T04:48:46"})["bounds_nm"], list(RISE_VR_BOUNDS))


if __name__ == "__main__":
    unittest.main()
