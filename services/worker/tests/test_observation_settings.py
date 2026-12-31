import unittest
from astropy.io import fits
from app.observation_settings import settings_from_header


class SettingsProvenanceTests(unittest.TestCase):
    def test_targname_is_used_when_object_is_missing(self):
        settings, _, _ = settings_from_header(fits.Header({"TARGNAME": "Kepler-90 i"}))
        self.assertEqual(settings["planet_name"], "Kepler-90 i")

    def test_target_metadata_retains_group_evidence_and_conflicting_headers(self):
        from app.observation_settings import target_metadata
        headers = [{"OBJECT": "TRAPPIST-1", "GROUPID": "06-26_T1e"}] * 2 + [
            {"OBJECT": "TRAPPIST-1", "GROUPID": "06-26_T1d", "OBSERVER": "private"},
            {"OBJECT": "bad\nname", "GROUPID": "x" * 261},
        ]
        result = target_metadata(headers)
        self.assertIn({"key": "OBJECT", "value": "TRAPPIST-1", "count": 3}, result)
        self.assertIn({"key": "GROUPID", "value": "06-26_T1e", "count": 2}, result)
        self.assertIn({"key": "GROUPID", "value": "06-26_T1d", "count": 1}, result)
        self.assertEqual(len(result), 3)

    def test_lco_v_uses_the_exotic_standard_band_and_its_published_bounds(self):
        from exotic.api.filters import fwhm
        settings, sources, _ = settings_from_header(fits.Header({"ORIGIN": "LCOGT", "FILTER": "V"}))
        self.assertEqual(settings["filter_name"], "Johnson V")
        self.assertIn(settings["filter_name"], fwhm)
        self.assertEqual((settings["filter_min_nm"], settings["filter_max_nm"]), (502.8, 586.8))
        self.assertEqual(sources["filter_name"]["detail"], "FITS FILTER: V")
        self.assertIn("EXOTIC 4.3.1", sources["filter_min_nm"]["detail"])
        #other observatories keep own filter identity
        for header in ({"ORIGIN": "LCOGT", "FILTER": "v"}, {"ORIGIN": "OTHER", "FILTER": "V"}):
            other, _, _ = settings_from_header(fits.Header(header))
            self.assertEqual(other["filter_name"], header["FILTER"])
            self.assertIsNone(other["filter_min_nm"])

    def test_cecilia_header_distinguishes_actual_values_from_assumptions(self):
        settings, sources, _ = settings_from_header(fits.Header({
            "OBJECT": "CoRoT-2", "TELESCOP": "Cecilia ", "FILTER": "Clear",
            "LATITUDE": 31.68, "LONGITUD": 110.88, "OBSERVAT": "Whipple Observatory",
        }))
        self.assertEqual(settings["longitude"], -110.88)
        self.assertEqual(settings["elevation"], 1268)
        self.assertEqual(settings["planet_name"], "CoRoT-2")
        self.assertEqual(sources["planet_name"]["kind"], "missing")
        self.assertEqual(settings["filter_name"], "MObs CV")
        self.assertEqual(settings["pixel_binning"], "2x2")
        self.assertEqual(sources["latitude"]["kind"], "header")
        for name in ("longitude", "elevation", "filter_name", "pixel_binning"):
            self.assertEqual(sources[name]["kind"], "assumed", name)
        self.assertIsNone(settings["filter_min_nm"])
        self.assertIsNone(settings["filter_max_nm"])

    def test_numeric_designations_and_stellar_components_are_not_rewritten_as_planet_b(self):
        for name in ["TOI-836.01", "KOI-1843.03", "EPIC 201170410.02", "WASP-77 A b"]:
            settings, sources, _ = settings_from_header(fits.Header({"OBJECT": name}))
            self.assertEqual(settings["planet_name"], name)
            self.assertEqual(sources["planet_name"]["kind"], "header")
        for name in ["WASP-77 B", "Kepler-90", "TOI-700"]:
            settings, sources, _ = settings_from_header(fits.Header({"OBJECT": name}))
            self.assertEqual(settings["planet_name"], name)
            self.assertEqual(sources["planet_name"]["kind"], "missing")

    def test_offset_field_labels_name_their_host_or_planet(self):
        for label, name, kind in [("WASP-3_field_center", "WASP-3", "missing"), ("WASP-12 field centre", "WASP-12", "missing"),
                                  ("WASP-12b_fld2", "WASP-12 b", "header")]:
            settings, sources, _ = settings_from_header(fits.Header({"OBJECT": label}))
            self.assertEqual((settings["planet_name"], sources["planet_name"]["kind"]), (name, kind), label)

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


class SpeculoosSettingsTests(unittest.TestCase):
    def header(self, **changes):
        import json
        from pathlib import Path
        values = json.loads((Path(__file__).with_name("fixtures") / "eso" / "headers.json").read_text())["headers"]["science"]
        return {**values, **changes}

    def test_speculoos_frames_get_the_verified_site_and_sloan_passband(self):
        settings, sources, instrument = settings_from_header(self.header())
        self.assertEqual(instrument, "eso")
        self.assertEqual((settings["latitude"], settings["longitude"], settings["elevation"]), (-24.6161111111, -70.3905555556, 2482))
        self.assertEqual((settings["filter_name"], settings["filter_min_nm"], settings["filter_max_nm"]), ("Sloan r", 553.1, 693.1))
        self.assertEqual(settings["pixel_binning"], "1x1")
        unverified, sources, _ = settings_from_header(self.header(FILTER="Exo"))
        self.assertEqual(sources["filter_name"]["kind"], "missing")
        iz, sources, _ = settings_from_header(self.header(FILTER="I+z"))
        self.assertEqual((iz["filter_name"], iz["filter_min_nm"], iz["filter_max_nm"]), ("SPECULOOS I+z", 727.1, 968.4))
        self.assertEqual(sources["filter_name"]["kind"], "header")

    def test_speculoos_labels_name_the_planet_without_the_programme_prefix(self):
        for label, name, kind in (("CH_WASP-144B", "WASP-144 b", "header"), ("Ch_Wasp-163", "Wasp-163", "missing"),
                                  ("CH_HATS-48 A", "HATS-48 A", "missing")):
            with self.subTest(label=label):
                settings, sources, _ = settings_from_header(self.header(OBJECT=label))
                self.assertEqual((settings["planet_name"], sources["planet_name"]["kind"]), (name, kind))


class NoirlabSettingsTests(unittest.TestCase):
    def header(self, layout, **changes):
        import json
        from pathlib import Path
        values = json.loads((Path(__file__).with_name("fixtures") / "noirlab" / "transcoded-headers.json").read_text())[layout]
        return {**values, **changes}

    def test_each_camera_gets_its_verified_site_and_standard_passband(self):
        for layout, place, band in (("ct09m-roi1024", (-30.1697, -70.8065, 2207), "Cousins R"),
                                    ("y4kcam-2x2", (-30.1697, -70.8065, 2207), "Cousins I"),
                                    ("soi-563", (-30.2379, -70.7336, 2713), "Cousins I")):
            with self.subTest(layout=layout):
                settings, sources, instrument = settings_from_header(self.header(layout))
                self.assertEqual(instrument, "noirlab")
                self.assertEqual((settings["latitude"], settings["longitude"], settings["elevation"]), place)
                self.assertEqual(settings["filter_name"], band)
                self.assertEqual(sources["filter_name"]["kind"], "header")
                self.assertLess(settings["filter_min_nm"], settings["filter_max_nm"])

    def test_a_label_that_names_no_planet_uses_the_host_the_telescope_pointed_at(self):
        settings, sources, _ = settings_from_header(self.header("ct09m-roi1024", OBJECT="pointing", NLHOST="WASP-29"))
        self.assertEqual((settings["planet_name"], sources["planet_name"]["kind"]), ("WASP-29", "missing"))
        self.assertEqual(sources["planet_name"]["detail"], "FITS OBJECT: pointing; the telescope pointed at WASP-29; select the planet")
        settings, sources, _ = settings_from_header(self.header("ct09m-roi1024", OBJECT="wasp19b", NLHOST="WASP-19"))
        self.assertEqual((settings["planet_name"], sources["planet_name"]["kind"]), ("wasp19 b", "header"))
        for suffix in ("b", "r"):
            header = self.header("ct09m-roi1024", NLLAYOUT="ct09m-quad-1x1", NAXIS1=2046, NAXIS2=2046,
                                 OBJECT="NGC2215" + suffix, FILTER2=suffix, NLHOST="TOI-2538")
            settings, sources, _ = settings_from_header(header)
            self.assertEqual((settings["planet_name"], sources["planet_name"]["kind"]), ("TOI-2538", "missing"))
        settings, _, _ = settings_from_header(self.header("ct09m-roi1024", OBJECT="pointing"))
        self.assertEqual(settings["planet_name"], "pointing")  #imported before hosts were recorded
        header = self.header("ct09m-roi1024", OBJECT="pointing", NLHOST="WASP-29")
        header.pop("NLLAYOUT")
        self.assertEqual(settings_from_header(header)[0]["planet_name"], "pointing")

    def test_frames_not_written_by_the_importer_are_not_treated_as_noirlab(self):
        header = self.header("ct09m-roi1024")
        header.pop("NLLAYOUT")
        _, _, instrument = settings_from_header(header)
        self.assertNotEqual(instrument, "noirlab")
