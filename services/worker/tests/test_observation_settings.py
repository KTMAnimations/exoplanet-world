import unittest
from astropy.io import fits
from app.observation_settings import settings_from_header


class SettingsProvenanceTests(unittest.TestCase):
    def test_cecilia_header_distinguishes_actual_values_from_assumptions(self):
        settings, sources, _ = settings_from_header(fits.Header({
            "OBJECT": "CoRoT-2", "TELESCOP": "Cecilia ", "FILTER": "Clear",
            "LATITUDE": 31.68, "LONGITUD": 110.88, "OBSERVAT": "Whipple Observatory",
        }))
        self.assertEqual(settings["longitude"], -110.88)
        self.assertEqual(settings["elevation"], 1268)
        self.assertEqual(settings["planet_name"], "CoRoT-2 b")
        self.assertEqual(settings["filter_name"], "MObs CV")
        self.assertEqual(settings["pixel_binning"], "2x2")
        self.assertEqual(sources["latitude"]["kind"], "header")
        for name in ("longitude", "elevation", "planet_name", "filter_name", "pixel_binning"):
            self.assertEqual(sources[name]["kind"], "assumed", name)
        self.assertIsNone(settings["filter_min_nm"])
        self.assertIsNone(settings["filter_max_nm"])

    def test_explicit_header_values_override_defaults(self):
        settings, sources, _ = settings_from_header(fits.Header({
            "OBJECT": "Example c", "TELESCOP": "Cecilia", "FILTER": "V",
            "LATITUDE": 32, "LONGITUDE": 110, "ELEVATION": 1500, "CCDSUM": "1 2",
        }))
        self.assertEqual(settings["planet_name"], "Example c")
        self.assertEqual(settings["longitude"], 110)
        self.assertEqual(settings["elevation"], 1500)
        self.assertEqual(settings["pixel_binning"], "1x2")
        for name in ("planet_name", "latitude", "longitude", "elevation", "pixel_binning", "filter_name"):
            self.assertEqual(sources[name]["kind"], "header", name)

    def test_observatory_alone_does_not_identify_an_instrument(self):
        for observatory in ("Whipple Observatory", "Table Mountain"):
            settings, sources, instrument = settings_from_header(fits.Header({"OBSERVAT": observatory}))
            self.assertIsNone(instrument)
            self.assertEqual(settings["filter_name"], "")
            self.assertEqual(settings["pixel_binning"], "")
            self.assertIsNone(settings["elevation"])
            self.assertTrue(all(source["kind"] == "missing" for source in sources.values()))

    def test_unknown_location_and_missing_filter_remain_empty(self):
        settings, _, _ = settings_from_header(fits.Header({"TELESCOP": "Donald"}))
        self.assertIsNone(settings["latitude"])
        self.assertIsNone(settings["longitude"])
        self.assertIsNone(settings["elevation"])
        self.assertEqual(settings["filter_name"], "")

    def test_invalid_header_values_do_not_fall_back_to_assumptions(self):
        settings, sources, _ = settings_from_header(fits.Header({
            "TELESCOP": "Cecilia", "LATITUDE": "nan", "LONGITUD": 200,
            "ELEVATION": "bad", "XBINNING": 2.5, "YBINNING": 2,
        }))
        for name in ("latitude", "longitude", "elevation", "pixel_binning"):
            self.assertEqual(sources[name]["kind"], "missing")
        self.assertIsNone(settings["latitude"])
        self.assertEqual(settings["pixel_binning"], "")

    def test_generic_usa_longitude_is_not_flipped(self):
        settings, sources, _ = settings_from_header(fits.Header({"COUNTRY": "USA", "LONGITUD": 144.8}))
        self.assertEqual(settings["longitude"], 144.8)
        self.assertEqual(sources["longitude"]["kind"], "header")

    def test_named_telescope_at_another_site_gets_no_site_defaults(self):
        settings, _, _ = settings_from_header(fits.Header({"TELESCOP": "Cecilia", "OBSERVAT": "Another site"}))
        self.assertIsNone(settings["elevation"])
        self.assertIsNone(settings["latitude"])
        self.assertIsNone(settings["longitude"])

    def test_optional_exposure_and_pixel_scale_are_never_guessed(self):
        from app.inspector import _number
        for value in (None, "invalid", "nan", 0, -1):
            header = fits.Header() if value is None else fits.Header({"IM_SCALE": value})
            self.assertIsNone(_number(header, ("IM_SCALE", "PIXSCALE")))
        self.assertEqual(_number(fits.Header({"IM_SCALE": 5.210}), ("IM_SCALE",)), 5.210)
