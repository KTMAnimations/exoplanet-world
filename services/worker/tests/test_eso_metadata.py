import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from astropy.io import fits

from app import eso_metadata
from app.aavso_filters import accepted
from app.eso_metadata import (FILTERS, FILTER_ERROR, RAW_SECTION, acknowledgement, equipment_from_metadata, filter_profile,
                              is_speculoos, listing_filter_error, metadata, observing_site, validate_header, validate_selection)

FIXTURES = Path(__file__).with_name("fixtures") / "eso"
# Public ESO frames: SPECU3.2021-07-06T22:47:37.070 (science, Ch_Wasp-163) and
# SPECU3.2021-07-15T11:02:49.310 / 11:13:23.360 / 11:00:12.010 (bias, dark, r' flat).
HEADERS = json.loads((FIXTURES / "headers.json").read_text())["headers"]
SITE = {"latitude": -24.6161111111, "longitude": -70.3905555556, "elevation": 2482}


def trimmed(header):
    return {**header, "NAXIS2": 2048, "RAWSEC": RAW_SECTION}


def as_header(values):
    """An astropy header with ESO's HIERARCH keywords written explicitly."""
    return fits.Header([("HIERARCH " + key if " " in key else key, value) for key, value in values.items()])


class MetadataTests(unittest.TestCase):
    def test_original_headers_validate_for_their_own_role_only(self):
        for role, header in HEADERS.items():
            with self.subTest(role=role):
                validate_header(header, role)
                validate_header(as_header(header), role)
                validate_header(trimmed(header), role)
        for header, role in ((HEADERS["science"], "bias"), (HEADERS["bias"], "dark"),
                             (HEADERS["dark"], "flat"), (HEADERS["flat"], "science"), (HEADERS["science"], "other")):
            with self.subTest(role=role), self.assertRaises(ValueError):
                validate_header(header, role)

    def test_hierarch_keywords_are_read_from_astropy_headers(self):
        header = as_header(HEADERS["science"])
        self.assertEqual(header.get("ESO DPR CATG"), "SCIENCE")
        self.assertEqual(metadata(header)["eso"]["ESO OBS PROG ID"], "0107.A-9009(C)")

    def test_telescope_camera_pairing_geometry_and_timing_fail_closed(self):
        science = HEADERS["science"]
        self.assertTrue(is_speculoos(science))
        self.assertFalse(is_speculoos({**science, "TELESCOP": "SPECULOOS-IO"}))
        self.assertFalse(is_speculoos({**science, "INSTRUME": "SPECULOOS5"}))
        for change in ({"NAXIS2": 2048}, {"NAXIS2": 2000, "RAWSEC": RAW_SECTION}, {"RAWSEC": RAW_SECTION},
                       {"BITPIX": -32}, {"XBINNING": 2}, {"YORGSUBF": 20}, {"XPIXSZ": 27.0},
                       {"EXPTIME": 0.}, {"EXPTIME": True}, {"TIMESYS": "TT"}, {"DATE-OBS": "2021-07-06"},
                       {"DATE-OBS": "2021-13-06T22:47:37.070"}, {"FILTER": "Exo"}, {"FILTER": "B"},
                       {"ESO DPR CATG": "CALIB"}, {"TELESCOP": "SPECULOOS-IO"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_header({**science, **change})
        with self.assertRaisesRegex(ValueError, "filter is not verified"):
            validate_header({**science, "FILTER": "Exo"})
        with self.assertRaises(ValueError):
            validate_header({**HEADERS["bias"], "EXPTIME": 5.}, "bias")
        with self.assertRaises(ValueError):
            validate_header({**HEADERS["flat"], "FILTER": ""}, "flat")

    def test_sloan_filters_use_exotic_standard_bands_and_aavso_codes(self):
        try:
            from exotic.api.filters import fwhm
        except ImportError:
            fwhm = None
        for band, code in (("g'", "SG"), ("r'", "SR"), ("i'", "SI"), ("z'", "SZ")):
            profile = filter_profile({**HEADERS["science"], "FILTER": band})
            self.assertEqual(profile["code"], code)
            self.assertTrue(accepted(code, profile["name"]))
            self.assertIsNone(listing_filter_error(band))
            if fwhm is not None:
                self.assertEqual(fwhm[profile["name"]]["name"], code)
                self.assertEqual([float(value) for value in fwhm[profile["name"]]["fwhm"]], profile["bounds_nm"])
        self.assertIsNone(filter_profile({**HEADERS["science"], "FILTER": "Exo"}))
        self.assertEqual(listing_filter_error("Exo"), FILTER_ERROR)
        self.assertIsNone(filter_profile({**HEADERS["science"], "TELESCOP": "Liverpool Telescope"}))
        self.assertEqual(set(FILTERS), {"g'", "r'", "i'", "z'", "I+z"})

    def test_i_plus_z_is_a_custom_band_from_the_published_system_efficiency(self):
        validate_header({**HEADERS["science"], "FILTER": "I+z"})
        profile = filter_profile({**HEADERS["science"], "FILTER": "I+z"})
        self.assertEqual((profile["code"], profile["name"], profile["bounds_nm"]), ("N/A", "SPECULOOS I+z", [727.1, 968.4]))
        self.assertTrue(profile["custom"])
        self.assertIn("SPECULOOS_S.iz_old", profile["source"])
        self.assertIsNone(listing_filter_error("I+z"))
        # Not an EXOTIC standard name, so EXOTIC reports it in its custom form with these bounds.
        try:
            from exotic.api.filters import fwhm, fwhm_alias
        except ImportError:
            fwhm = fwhm_alias = {}
        self.assertNotIn(profile["name"], {**fwhm, **fwhm_alias})
        self.assertTrue(accepted("N/A", "Custom"))

    def test_metadata_keeps_reviewed_keys_only_and_ignores_other_observatories(self):
        setup = metadata(as_header(trimmed(HEADERS["science"])))
        self.assertEqual(setup["instrument"], "eso")
        self.assertEqual(setup["eso"]["RAWSEC"], RAW_SECTION)
        self.assertNotIn("SWSERIAL", setup["eso"])
        json.dumps(setup)
        self.assertEqual(metadata({"TELESCOP": "Liverpool Telescope"}), {})

    def test_equipment_site_and_acknowledgement(self):
        setup = {**metadata(trimmed(HEADERS["science"])), **SITE}
        equipment = equipment_from_metadata(setup)
        self.assertEqual(equipment["site_name"], "SPECULOOS-South Observatory (Paranal)")
        self.assertEqual(equipment["telescope"], "SPECULOOS-South Ganymede")
        self.assertEqual(equipment["equipment_name"], "SPECULOOS-South Ganymede SR")
        self.assertLessEqual(len(equipment["equipment_name"]), 45)
        self.assertEqual((equipment["aperture"], equipment["focal_length"], equipment["camera"]), ("1000", "8000", "Andor iKon-L 936"))
        self.assertEqual((equipment["gain"], equipment["readout_noise"]), ("1.04", "6.2"))
        self.assertEqual((equipment["width"], equipment["height"], equipment["pixel_width"]), ("2048", "2048", "13.5"))
        self.assertEqual((equipment["latitude"], equipment["longitude"], equipment["altitude"]),
                         ("-24.6161111111", "-70.3905555556", "2482"))
        # One equipment record per telescope and filter: the programme is credited in each observation's notes.
        self.assertEqual(equipment["program"], "Public ESO archive data; calibrated with the archive's bias, dark and flat frames")
        self.assertNotIn("0107", equipment["extra_comments"])
        self.assertEqual(acknowledgement("113.26XW.001"), "Based on observations collected at the European Southern "
                                                          "Observatory under ESO programme 113.26XW.001.")
        for bad in ("", "0107.A-9009(C); DROP", None):
            with self.subTest(programme=bad), self.assertRaises(ValueError):
                acknowledgement(bad)
        for change in ({"latitude": 28.76}, {"elevation": 2400}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                equipment_from_metadata({**setup, **change})
        with self.assertRaises(ValueError):
            equipment_from_metadata({**setup, "eso": {**setup["eso"], "FILTER": "Exo"}})
        iz = equipment_from_metadata({**setup, "eso": {**setup["eso"], "FILTER": "I+z"}})
        self.assertEqual((iz["equipment_name"], iz["filters"]), ("SPECULOOS-South Ganymede I+z", "Astrodon I+z"))
        self.assertEqual(equipment["filters"], "Sloan r'")
        self.assertEqual(observing_site(), {"name": "SPECULOOS-South Observatory (Paranal)", **SITE})
        callisto = {**setup, "eso": {**setup["eso"], "INSTRUME": "SPECULOOS4", "TELESCOP": "SPECULOOS-CALLISTO",
                                     "ESO OBS PROG ID": "116.29GM.001", "FILTER": "z'"}}
        self.assertEqual(equipment_from_metadata(callisto)["equipment_name"], "SPECULOOS-South Callisto SZ")

    def test_selection_must_use_the_verified_band_site_and_binning(self):
        header = trimmed(HEADERS["science"])
        selection = SimpleNamespace(pixel_binning="1x1", filter_name="Sloan r", filter_min_nm=553.1, filter_max_nm=693.1,
                                    **SITE)
        validate_selection(header, selection)
        for change in ({"pixel_binning": "2x2"}, {"filter_name": "Custom"}, {"filter_max_nm": 700.}, {"latitude": -24.7}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_selection(header, SimpleNamespace(**{**vars(selection), **change}))

    def test_module_loads_without_the_worker_package(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("standalone_eso_metadata", eso_metadata.__file__)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.filter_profile(HEADERS["science"])["code"], "SR")


if __name__ == "__main__":
    unittest.main()
