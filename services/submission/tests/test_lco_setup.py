import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from app.automation import SubmissionError
from app.lco_setup import setup_from_metadata, validate_report, MUSCAT
from app.setup import equipment_fields, setup_for_job


def metadata():
    #values from the real ogg file
    return {"instrument": "lco", "latitude": 20.7069, "longitude": -156.258, "elevation": 3050.6,
            "filter": "Na_D", "width": 2048, "height": 2048,
            "lco": {"ORIGIN": "LCOGT", "SITEID": "ogg", "TELID": "2m0a", "INSTRUME": "ep02", "FILTER": "Na_D",
                    "CCDSUM": "1 1", "PIXSCALE": .267, "GAIN": 1., "RDNOISE": 12., "CONFMODE": "MUSCAT_FAST",
                    "CCDXPIXE": 2048., "CCDYPIXE": 2048., "DETECTOR": "UNKNOWN"}}


def qhy_metadata():
    result = metadata()
    result.update(latitude=20.7069694, longitude=-156.2575333, elevation=3037., width=2377, height=1600, filter="V")
    result["lco"].update(TELID="0m4c", INSTRUME="sq30", FILTER="V", PIXSCALE=.734, RDNOISE=3., CONFMODE="central30x20")
    return result


def cpt_qhy_metadata():
    #original cpt header no account data
    result = qhy_metadata()
    result.update(latitude=-32.3806333, longitude=20.8099333, elevation=1760.,
                  width=2400, height=2400, filter="Johnson V")
    result["lco"].update(SITEID="cpt", TELID="0m4b", INSTRUME="sq45", PIXSCALE=.74,
                         RDNOISE=3.2, CONFMODE="central30x30", FILTER="V")
    return result


class EquipmentCommentLimitTests(unittest.TestCase):
    def test_every_inventoried_camera_and_filter_fits_exosite_comment_limit(self):
        from app.setup import COMMENTS_LIMIT, equipment_description
        services = Path(__file__).resolve().parents[2]
        cases = json.loads((services / "worker/tests/fixtures/lco-equipment-inventory.json").read_text())["cases"]
        catalog = json.loads((services / "submission/app/lco-filters.json").read_text())["filters"]
        checked = 0
        for case in cases:
            for row in catalog:
                m = json.loads(json.dumps(case["metadata"]))
                m.update(latitude=0, longitude=0, elevation=0, filter=row["name"])
                m["lco"]["FILTER"] = row["aliases"][0]
                try:
                    setup = setup_from_metadata(m)
                except (SubmissionError, ValueError):
                    continue  #camera does not offer that filter
                description = equipment_description(setup)
                with self.subTest(camera=m["lco"]["INSTRUME"], filter=row["name"]):
                    self.assertLessEqual(len(description), COMMENTS_LIMIT)
                    self.assertIn(setup["full_name"], description)
                    self.assertIn("BANZAI", description)
                checked += 1
        self.assertGreater(checked, 20)

    def test_accepted_descriptions_are_unchanged_and_long_ones_use_the_compact_form(self):
        from app.setup import equipment_description
        accepted = setup_from_metadata(cpt_qhy_metadata())
        self.assertIn("gain/read noise describe the BANZAI image, not raw detector counts", equipment_description(accepted),
                      "Existing equipment keeps matching its saved description")
        tfn = cpt_qhy_metadata()
        tfn.update(filter="Astrodon ExoPlanet-BB")
        tfn["lco"].update(SITEID="tfn", TELID="0m4a", INSTRUME="sq32", FILTER="Astrodon-Exo", RDNOISE=3.18)
        setup = setup_from_metadata(tfn)
        description = equipment_description(setup)
        self.assertEqual(len(setup["equipment_name"]), 45)
        self.assertIn("LCO TFN 0m4a sq32 Astrodon ExoPlanet-BB 1x1 central30x30", description)
        self.assertNotIn("Full equipment name", description)
        self.assertLess(len(description), 500)
        fields = {field.key: field.value for field in equipment_fields(setup, "42")}
        self.assertEqual(fields["comments"], description, "Creation and matching use the same text")


class LcoSetupTests(unittest.TestCase):
    def test_real_muscat_identity_uses_documented_pixels_and_effective_focal_length(self):
        m = metadata()
        setup = setup_from_metadata(m)
        self.assertEqual(setup["site_name"], "LCO OGG 2m0a")
        self.assertEqual(setup["aperture"], "2000")
        self.assertEqual(setup["focal_length"], "10429")
        self.assertEqual(setup["pixel_width"], "13.5")
        self.assertIn("Pixis 2048B", setup["camera"])
        self.assertIn("ep02 Na_D 1x1 MUSCAT_FAST", setup["equipment_name"])
        self.assertEqual(setup["gain"], "1.0")
        fields = {field.key: field.value for field in equipment_fields(setup, "42")}
        self.assertIn("BANZAI", fields["comments"])
        self.assertIn("FITS PIXSCALE", fields["comments"])
        self.assertNotIn("NASA", fields["comments"])
        self.assertEqual(setup["linearity"], "")  #saturation is not linearity

    def test_all_documented_muscat_channels_keep_distinct_detector_identity(self):
        names = set()
        for site, cameras in MUSCAT.items():
            for camera, channel in cameras.items():
                m = metadata()
                m["lco"].update(SITEID=site, INSTRUME=camera)
                m["lco"]["FILTER"] = {"r": "Na_D", "g": "g_narrow", "i": "i_narrow", "zs": "z_narrow"}[channel]
                m["filter"] = m["lco"]["FILTER"]
                setup = setup_from_metadata(m)
                names.add(setup["equipment_name"])
                self.assertIn("Sophia" if channel == "zs" else "Pixis", setup["camera"])
                self.assertLessEqual(len(setup["camera"]), 45)
                self.assertLessEqual(len(setup["equipment_name"]), 45)
                self.assertLessEqual(len(next(field.value for field in equipment_fields(setup, "42") if field.key == "comments")), 1023)
        self.assertEqual(len(names), 8)

    def test_legacy_readout_placeholder_matches_an_omitted_mode(self):
        m = metadata()
        m.update(filter="Sloan i", width=4096, height=4096)
        m["lco"].update(SITEID="lsc", TELID="1m0a", INSTRUME="fl15", FILTER="ip", PIXSCALE=.389)
        del m["lco"]["CONFMODE"]
        expected = setup_from_metadata(m)
        for placeholder in ("N/A", " n/a "):
            m["lco"]["CONFMODE"] = placeholder
            setup = setup_from_metadata(m)
            self.assertEqual(setup, expected)
            self.assertEqual(setup["filters"], "Sloan i")
            self.assertIn("readout not recorded", setup["extra_comments"])
            self.assertEqual(m["lco"]["CONFMODE"], placeholder)
        m["lco"]["CONFMODE"] = "fast/slow"
        with self.assertRaises(SubmissionError):
            setup_from_metadata(m)
        m["lco"]["CONFMODE"] = "N/A"
        m["filter"] = "N/A"
        with self.assertRaises(SubmissionError):
            setup_from_metadata(m)

    def test_long_equipment_names_keep_distinct_modes_and_full_details(self):
        labels = []
        for ending in ("A", "B"):
            m = metadata()
            m["lco"]["CONFMODE"] = "MUSCAT_" + "X" * 32 + ending
            setup = setup_from_metadata(m)
            labels.append(setup["equipment_name"])
            self.assertLessEqual(len(setup["equipment_name"]), 45)
            self.assertIn(m["lco"]["CONFMODE"], setup["extra_comments"])
            self.assertEqual(setup_from_metadata(m)["equipment_name"], setup["equipment_name"])
        self.assertNotEqual(*labels)

    def test_binned_images_keep_physical_sensor_geometry_and_same_focal_length(self):
        m = metadata()
        m.update(width=1024, height=1024)
        m["lco"].update(CCDSUM="2 2", PIXSCALE=.534)
        setup = setup_from_metadata(m)
        self.assertEqual((setup["width"], setup["height"], setup["pixel_width"]), ("2048", "2048", "13.5"))
        self.assertEqual(setup["focal_length"], "10429")
        self.assertIn("2x2", setup["equipment_name"])

    def test_sinistro_has_its_own_verified_profile(self):
        m = metadata()
        m.update(width=4096, height=4096, filter="Sloan r")
        m["lco"].update(SITEID="lsc", TELID="1m0a", INSTRUME="fa15", PIXSCALE=.389, FILTER="rp", CONFMODE="full_frame")
        setup = setup_from_metadata(m)
        self.assertEqual((setup["aperture"], setup["width"], setup["pixel_width"]), ("1000", "4096", "15"))
        self.assertIn("Fairchild", setup["camera"])

    def test_retired_lco_cameras_have_their_own_verified_profiles(self):
        #values from real processed frames
        cases = [("tfn", "0m4b", "kb98", .58, (3054, 2042), ("400", "3072", "2048", "9", "3201"), "SBIG STL-6303 (kb98)"),
                 ("lsc", "1m0a", "fl03", .387, (4096, 4096), ("1000", "4096", "4096", "15", "7995"), "Sinistro Fairchild CCD486 (fl03)"),
                 ("elp", "1m0a", "kb74", .467, (2045, 2048), ("1000", "4096", "4096", "9", "7950"), "SBIG 4K x 4K CCD (kb74)", "2 2"),
                 ("ogg", "2m0a", "fs02", .30104, (2009, 2009), ("2000", "4096", "4096", "15", "20555"), "Spectral 4K x 4K CCD (fs02)", "2 2")]
        for site, telescope, camera, scale, (width, height), geometry, model, *binning in cases:
            m = metadata()
            m.update(width=width, height=height, filter="Sloan r")
            m["lco"].update(SITEID=site, TELID=telescope, INSTRUME=camera, PIXSCALE=scale, FILTER="rp", CONFMODE="default",
                            CCDSUM=binning[0] if binning else "1 1")
            with self.subTest(camera=camera):
                setup = setup_from_metadata(m)
                self.assertEqual((setup["aperture"], setup["width"], setup["height"], setup["pixel_width"], setup["focal_length"]), geometry)
                self.assertEqual(setup["camera"], model)
                #another camera's scale is refused
                m["lco"].update(PIXSCALE=scale * 1.5)
                with self.assertRaises(SubmissionError):
                    setup_from_metadata(m)

    def test_historical_cropped_qhy_uses_documented_physical_hardware(self):
        setup = setup_from_metadata(qhy_metadata())
        self.assertEqual(setup["site_name"], "LCO OGG 0m4c")
        self.assertEqual(setup["aperture"], "350")
        self.assertEqual((setup["width"], setup["height"], setup["pixel_width"]), ("9576", "6388", "3.76"))
        self.assertEqual(setup["focal_length"], "1057")
        self.assertEqual(setup["camera"], "QHY600 CMOS (Sony IMX455)")
        self.assertIn("image 2377 x 1600", setup["extra_comments"])
        self.assertIn("DeltaRho 350", setup["telescope"])
        self.assertLessEqual(len(setup["camera"]), 45)

    def test_cpt_sq45_and_relocated_or_new_qhy_ids_prepare_automatically(self):
        setup = setup_from_metadata(cpt_qhy_metadata())
        self.assertEqual(setup["site_name"], "LCO CPT 0m4b")
        self.assertEqual(setup["camera"], "QHY600 CMOS (Sony IMX455)")
        self.assertEqual((setup["aperture"], setup["width"], setup["height"], setup["pixel_width"]),
                         ("350", "9576", "6388", "3.76"))
        self.assertEqual(setup["focal_length"], "1048")
        self.assertIn("image 2400 x 2400", setup["extra_comments"])
        for site, camera, telescope in (("cpt", "sq39", "0m4a"), ("cpt", "sq42", "0m4a"),
                                        ("elp", "sq41", "0m4a"), ("elp", "sq46", "0m4b"),
                                        ("coj", "sq38", "0m4b"), ("ogg", "sq35", "0m4c"),
                                        ("lsc", "sq43", "0m4a"), ("cpt", "sq99", "0m4b")):
            m = cpt_qhy_metadata()
            m["lco"].update(SITEID=site, INSTRUME=camera, TELID=telescope)
            with self.subTest(site=site, camera=camera):
                result = setup_from_metadata(m)
                self.assertEqual(result["site_name"], f"LCO {site.upper()} {telescope}")
                self.assertIn(camera, result["equipment_name"])
                self.assertEqual(result["camera"], setup["camera"])

    def test_qhy_family_recognition_preserves_identity_and_geometry_checks(self):
        for change in ({"ORIGIN": "OTHER"}, {"SITEID": "unknown"}, {"TELID": "1m0a"},
                       {"INSTRUME": "sq45extra"}, {"INSTRUME": "sq1"}, {"INSTRUME": "ff45"},
                       {"PIXSCALE": .389}, {"CCDSUM": "1 2"}, {"GAIN": "nan"}, {"RDNOISE": None}):
            m = cpt_qhy_metadata()
            m["lco"].update(change)
            with self.subTest(change=change), self.assertRaises(SubmissionError):
                setup_from_metadata(m)
        m = cpt_qhy_metadata()
        m["width"] = 9577
        with self.assertRaises(SubmissionError):
            setup_from_metadata(m)

    def test_unknown_cameras_and_inconsistent_geometry_fail_before_creating_equipment(self):
        #replacement camera named by channel
        replaced = metadata()
        replaced["lco"].update(INSTRUME="ep99")
        self.assertRegex(setup_from_metadata(replaced)["camera"], r"^MuSCAT[34] \w+-channel camera \(ep99\)$")
        for change in ({"INSTRUME": "xx99"}, {"SITEID": "elp"}, {"TELID": "1m0a"}, {"PIXSCALE": 5.21},
                       {"CCDSUM": "1 2"}, {"CCDSUM": "bad"}, {"GAIN": "nan"}, {"RDNOISE": None}, {"FILTER": "g_narrow"}):
            m = metadata()
            m["lco"].update(change)
            with self.subTest(change=change), self.assertRaises(SubmissionError):
                setup_from_metadata(m)

    def test_completed_job_setup_still_validates_observing_coordinates(self):
        with tempfile.TemporaryDirectory() as directory:
            job = uuid4()
            root = Path(directory) / str(job)
            root.mkdir()
            m = metadata()
            path = root / "observing-setup.json"
            path.write_text(json.dumps(m))
            self.assertEqual(setup_for_job(Path(directory), job)["instrument"], "lco")
            m["longitude"] = 181
            path.write_text(json.dumps(m))
            with self.assertRaises(SubmissionError):
                setup_for_job(Path(directory), job)

    def test_existing_completed_cpt_result_can_prepare_without_rerunning_exotic(self):
        with tempfile.TemporaryDirectory() as directory:
            job = uuid4()
            root = Path(directory) / str(job)
            root.mkdir()
            path = root / "observing-setup.json"
            path.write_text(json.dumps(cpt_qhy_metadata()))
            before = path.read_bytes()
            self.assertEqual(setup_for_job(Path(directory), job)["site_name"], "LCO CPT 0m4b")
            self.assertEqual(path.read_bytes(), before)

    def test_documented_narrowband_requires_matching_fitted_passband(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.txt"
            for bounds, accepted in [([586., 592.2], True), ([589., 589.3], False), ([float("nan"), 592.2], False)]:
                path.write_text('#FILTER-XC=' + json.dumps({"fwhm": [{"value": value, "units": "nm"} for value in bounds]}) + '\n')
                if accepted:
                    validate_report(metadata(), path)
                else:
                    with self.assertRaisesRegex(SubmissionError, "586.*592.2"):
                        validate_report(metadata(), path)
            path.write_text("#FILTER=V\n")
            with self.assertRaises(SubmissionError):
                validate_report(metadata(), path)

    def test_qhy_narrowbands_are_checked_without_conflating_legacy_or_standard_filters(self):
        from app.lco_filters import filter_profile
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.txt"
            for code in ("H-Alpha", "OIII", "SII"):
                m = metadata()
                m["lco"].update(SITEID="ogg", TELID="0m4c", INSTRUME="sq30", FILTER=code)
                expected = filter_profile(m["lco"])["bounds_nm"]
                for bounds in (expected, [expected[0] - 10, expected[1] + 10]):
                    path.write_text('#FILTER-XC=' + json.dumps({"fwhm": [{"value": value, "units": "nm"} for value in bounds]}))
                    if bounds == expected:
                        validate_report(m, path)
                    else:
                        with self.assertRaises(SubmissionError):
                            validate_report(m, path)
                #same label differs on spectral
                m["lco"].update(TELID="2m0a", INSTRUME="fs01")
                validate_report(m, path)
            m["lco"].update(TELID="0m4c", INSTRUME="sq30", FILTER="V")
            validate_report(m, path)  #keep reviewed custom broad band reductions


if __name__ == "__main__":
    unittest.main()
