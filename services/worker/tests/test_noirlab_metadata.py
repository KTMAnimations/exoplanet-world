"""reviewed noirlab cameras sites and filters"""
import ast
import copy
import importlib.util
import json
from pathlib import Path
import unittest

from app import aavso_filters
from app import noirlab_metadata as meta

FIXTURES = Path(__file__).parent / "fixtures" / "noirlab"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


def ct09m(**changes):
    return {"DTTELESC": "ct09m", "DTINSTRU": "ccd_imager", "TELESCOP": "CTIO 0.9 meter telescope", "INSTRUME": "cfccd",
            "FILTERS": "dia r", "FILTER1": "dia", "FILTER2": "r", "FNAME1": "DIAFRAGM", "FNAME2": "RTek2", **changes}


def y4k(label):
    return {"DTTELESC": "ct1m", "DTINSTRU": "y4kcam", "TELESCOP": "ct1m", "INSTRUME": "Y4KCam", "FILTER": 4, "FILTERID": label}


def soi(first, second):
    return {"DTTELESC": "soar", "DTINSTRU": "soi", "TELESCOP": "SOAR 4.1m", "INSTRUME": "SOI", "FILTER1": first, "FILTER2": second}


class ProfileTests(unittest.TestCase):
    def test_sites_match_the_cited_positions(self):
        self.assertEqual(meta.SITES["CTIO"]["latitude"], -30.1697)
        self.assertEqual(meta.SITES["CTIO"]["longitude"], -70.8065)
        self.assertEqual(meta.SITES["CTIO"]["elevation"], 2207)
        self.assertEqual(meta.SITES["Cerro Pachón"]["elevation"], 2713)
        #soar location from noirlab page
        self.assertAlmostEqual(meta.SITES["Cerro Pachón"]["latitude"], -(30 + 14 / 60 + 16.41 / 3600), places=4)
        self.assertAlmostEqual(meta.SITES["Cerro Pachón"]["longitude"], -(70 + 44 / 60 + 1.11 / 3600), places=4)
        self.assertEqual({p["aperture"] for p in meta.PROFILES.values()}, {900, 1000, 4100})

    def test_acknowledgement_is_the_archive_wording(self):
        text = meta.acknowledgement()
        self.assertEqual(text, "This research uses services or data provided by the Astro Data Archive at NSF's NOIRLab. "
                               "NOIRLab is operated by the Association of Universities for Research in Astronomy (AURA), Inc. "
                               "under a cooperative agreement with the National Science Foundation.")
        self.assertEqual(meta.ACKNOWLEDGEMENT_SOURCE, "https://astroarchive.noirlab.edu/about/")

    def test_every_band_is_an_aavso_designation_with_its_exotic_name(self):
        for code, name in meta.BANDS.items():
            self.assertTrue(aavso_filters.accepted(code, name), code)

    def test_module_loads_alone_for_the_submission_service(self):
        source = Path(meta.__file__)
        tree = ast.parse(source.read_text())
        self.assertFalse([node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.level])
        spec = importlib.util.spec_from_file_location("standalone_noirlab_metadata", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.BANDS, meta.BANDS)

    def test_telescope_variants_found_in_the_archive_are_accepted(self):
        for telescope, instrument in (("SOAR telescope", "SOI"), ("SOAR telescope", "soi"), ("SOAR 4.1m", "SOI"), ("SOAR telescope", None)):
            header = {"DTTELESC": "soar", "DTINSTRU": "soi", "TELESCOP": telescope, **({"INSTRUME": instrument} if instrument else {})}
            self.assertEqual(meta.profile_for(header)["id"], "soar")
        self.assertIsNone(meta.profile_for({"DTTELESC": "soar", "DTINSTRU": "soi", "TELESCOP": "Blanco 4m"}))
        self.assertIsNone(meta.profile_for({"DTTELESC": "soar", "DTINSTRU": "goodman"}))
        self.assertIsNone(meta.profile_for({"telescope": "ct13m", "instrument": "andicam"}))
        self.assertEqual(meta.profile_for({"telescope": "ct1m", "instrument": "y4kcam"})["camera"], "Y4KCam")


class BandTests(unittest.TestCase):
    def test_ct09m_needs_the_open_diaphragm_and_matching_filter_names(self):
        self.assertEqual(meta.band(ct09m()), "R")
        for code, (expected, name) in meta.CT09M_BANDS.items():
            self.assertEqual(meta.band(ct09m(FILTER2=code, FNAME2=name, FILTERS=f"dia {code}")), expected)
        self.assertEqual(meta.band({"DTTELESC": "ct09m", "DTINSTRU": "ccd_imager", "FILTERS": "dia nv"}), "V")
        self.assertIsNone(meta.band(ct09m(FNAME2="VTek2")))
        self.assertIsNone(meta.band(ct09m(FILTER2="u", FNAME2="UTek2")))
        self.assertIsNone(meta.band(ct09m(FILTER2="ha", FNAME2="Ha")))
        self.assertIsNone(meta.band(ct09m(FILTER1="cb")))
        self.assertEqual(meta.band(ct09m(FILTER1="cb"), "flat"), "R")

    def test_y4kcam_labels_are_matched_exactly(self):
        for label, code in (("I bessell Soar", "I"), ("V", "V"), ("R", "R"), ("sdss-r", "SR"), ("g sloan", "SG"), ("sloan z", "SZ")):
            self.assertEqual(meta.band(y4k(label)), code)
        for label in ("b", "y", "v", "Ha", "u sloan", "", "I bessell"):
            self.assertIsNone(meta.band(y4k(label)), label)

    def test_legacy_tek_filter_positions_require_recorded_names(self):
        for position, name, expected in (("v", "Vtek#1", "V"), ("i", "I-KC#31 :8075/1500 3x3", "I"),
                                         ("z", "SLOAN z 4x4", "SZ"), ("v", "", None), ("z", "", None),
                                         ("i", "HST I 4x4", None), ("r", "Vtek#1", None)):
            header = ct09m(FILTER2=position, FNAME2=name, FILTERS=f"dia {position}")
            self.assertEqual(meta.band(header), expected)
            self.assertEqual(meta.band({**header, "FILTER1": "cb"}, "flat"), expected)
            self.assertIsNone(meta.band({**header, "FILTER1": "cb"}))

    def test_soi_uses_exactly_one_filter_wheel(self):
        self.assertEqual(meta.band(soi("s0000 Open", "s0005 I Bessell")), "I")
        self.assertEqual(meta.band(soi("s0012 g SDSS", "s0000 Open")), "SG")
        self.assertIsNone(meta.band(soi("s0012 g SDSS", "s0005 I Bessell")))
        self.assertIsNone(meta.band(soi("s0000 Open", "s0000 Open")))
        self.assertIsNone(meta.band(soi("s0000 Open", "s0021 Halpha")))
        self.assertIsNone(meta.band(soi("Open", "I Bessell")))

    def test_airmass_comes_from_airmass_or_secz_when_physical(self):
        self.assertEqual(meta.airmass({"AIRMASS": 1.2, "SECZ": 1.5}), 1.2)
        self.assertEqual(meta.airmass({"SECZ": "1.74"}), 1.74)
        self.assertIsNone(meta.airmass({"AIRMASS": .033}))  #2009 0.9 m headers
        self.assertIsNone(meta.airmass({"AIRMASS": "unknown"}))
        self.assertEqual(meta.airmass({"AIRMASS": .033, "SECZ": 1.1}), 1.1)


class LayoutTests(unittest.TestCase):
    def test_tek_index_matches_are_rechecked_against_every_amplifier(self):
        for layout, field in (("ct09m-window11", "TSEC11"), ("ct09m-window21", "CCDSEC"),
                              ("ct09m-dual", "ROISEC00"), ("ct09m-quad-1x1", "BSEC12"),
                              ("ct09m-quad-2x2", "TSEC22"), ("ct09m-upper", "DTCALDAT")):
            with self.subTest(layout=layout):
                headers = fixture(f"headers-{layout}.json")
                self.assertEqual(meta.layout_for(headers), layout)
                row = {k: headers[1].get(k) for k in ("NAXIS1", "NAXIS2", "CCDSUM", "AMPLIST", "TRIMSEC", "BIASSEC")}
                row.update(telescope="ct09m", instrument="ccd_imager")
                self.assertEqual(meta.row_layout(row), layout)
                self.assertIsNone(meta.row_layout({**row, "AMPLIST": "12"}))
                self.assertIsNone(meta.row_layout({**row, field: "[1:2,1:2]"}))
                del headers[1][field]
                self.assertIsNone(meta.layout_for(headers))
                headers[1][field] = "[1:2,1:2]"
                self.assertIsNone(meta.layout_for(headers))

    def test_soi_567_requires_matching_edges_and_amplifier_order(self):
        headers = fixture("headers-soi-567.json")
        self.assertEqual(meta.layout_for(headers), "soi-567")
        for key, value in (("NAXIS1", 568), ("EXTNAME", "im1"), ("DATASEC", "[29:540,1:2048]"),
                           ("BIASSEC", "[1:28,1:2048]"), ("DETSEC", "[1:1024,1:4096]")):
            changed = copy.deepcopy(headers)
            changed[2][key] = value
            self.assertIsNone(meta.layout_for(changed), key)

    def test_recorded_headers_match_one_verified_layout_each(self):
        for name, layout in (("headers-ct09m.json", "ct09m-roi1024"), ("headers-y4kcam-2x2.json", "y4kcam-2x2"),
                             ("headers-y4kcam-1x1.json", "y4kcam-1x1"), ("headers-soi-563.json", "soi-563"),
                             ("headers-soi-568.json", "soi-568")):
            self.assertEqual(meta.layout_for(fixture(name)), layout, name)

    def test_other_readouts_fail_closed(self):
        headers = fixture("headers-ct09m.json")
        for key, value in (("AMPLIST", "11 12 21 22"), ("NAXIS1", 1172), ("TRIMSEC", "[1:1024,1:1023]"), ("CCDSUM", "2 2")):
            changed = copy.deepcopy(headers)
            changed[1][key] = value
            self.assertIsNone(meta.layout_for(changed), key)
        changed = copy.deepcopy(fixture("headers-y4kcam-2x2.json"))
        changed[1]["CLIENTRC"] = "/home/dts/Config/osu4k_1amp.icf"
        self.assertIsNone(meta.layout_for(changed))
        changed = copy.deepcopy(fixture("headers-soi-563.json"))
        changed[2]["DETSEC"] = "[1:1024,1:4096]"
        self.assertIsNone(meta.layout_for(changed))
        self.assertIsNone(meta.layout_for(fixture("headers-soi-563.json")[:3]))

    def test_layout_pieces_tile_the_output_once_and_skip_overscan(self):
        for key, layout in meta.LAYOUTS.items():
            rows, columns = layout["shape"]
            boxes = []
            for index, (y0, y1, x0, x1), (dy, dx), (oy0, oy1, ox0, ox1) in layout["pieces"]:
                self.assertTrue(0 <= dy and dy + y1 - y0 <= rows and 0 <= dx and dx + x1 - x0 <= columns, key)
                self.assertTrue(x1 <= ox0 or ox1 <= x0, key)  #overscan columns lie outside kept columns
                boxes.append((dy, dy + y1 - y0, dx, dx + x1 - x0))
            for number, a in enumerate(boxes):
                for b in boxes[number + 1:]:
                    self.assertTrue(a[1] <= b[0] or b[1] <= a[0] or a[3] <= b[2] or b[3] <= a[2], key)
            self.assertEqual(sum((b[1] - b[0]) * (b[3] - b[2]) for b in boxes), rows * columns, key)

    def test_row_layouts_come_from_indexed_keys(self):
        rows = fixture("night-ct09m-2018-01-06.json")[1:]
        self.assertEqual({meta.row_layout(row) for row in rows}, {"ct09m-roi1024"})
        self.assertEqual(meta.row_layout({"telescope": "soar", "instrument": "soi"}), "")
        self.assertIsNone(meta.row_layout({"telescope": "ct1m", "instrument": "y4kcam", "NAXIS1": 1036, "NAXIS2": 1036, "CCDSUM": "4 4"}))


class HeaderTests(unittest.TestCase):
    def setUp(self):
        self.headers = fixture("transcoded-headers.json")

    def test_transcoded_headers_validate(self):
        for layout, header in self.headers.items():
            profile, found = meta.validate_header(header, "science")
            self.assertIs(found, meta.LAYOUTS[layout])
            self.assertEqual(profile["id"], found["profile"])

    def test_changed_role_site_filter_or_geometry_is_refused(self):
        header = self.headers["ct09m-roi1024"]
        for changes, message in (({"NLROLE": "flat"}, "role"), ({"SITELAT": -30.2379}, "site"), ({"FILTER": "Johnson V"}, "filter"),
                                 ({"NLBAND": "V"}, "filter"), ({"NAXIS1": 1074}, "geometry"), ({"NLLAYOUT": "soi-563"}, "geometry"),
                                 ({"EXPTIME": 0}, "EXPTIME"), ({"DATE-OBS": "2018-01-07"}, "DATE-OBS"),
                                 ({"DTTELESC": "ct4m"}, "camera")):
            with self.assertRaisesRegex(ValueError, message):
                meta.validate_header({**header, **changes}, "science")
        with self.assertRaisesRegex(ValueError, "role"):
            meta.validate_header(header, "bias")

    def test_metadata_keeps_only_reviewed_keys(self):
        header = self.headers["y4kcam-2x2"]
        setup = meta.metadata(header)
        self.assertEqual(setup["instrument"], "noirlab")
        self.assertEqual(set(setup["noirlab"]), {key for key in meta.KEYS if key in header})
        self.assertNotIn("OBSERVER", setup["noirlab"])
        self.assertEqual(meta.metadata({"TELESCOP": "Liverpool Telescope"}), {})
        self.assertEqual(meta.metadata({key: value for key, value in header.items() if key != "NLLAYOUT"}), {})

    def test_equipment_for_each_camera(self):
        expected = {
            "ct09m-roi1024": ("CTIO 0.9 m Tek2K Cousins R", "900", "12345", "3", "12", "Cousins R"),
            "y4kcam-2x2": ("CTIO 1.0 m Y4KCam Cousins I", "1000", "10706", "1.44", "7", "Cousins I"),
            "soi-563": ("SOAR 4.1 m SOI Cousins I", "4100", "40181", "", "", "Cousins I"),
        }
        liverpool = {"instrument", "site_name", "equipment_name", "latitude", "longitude", "altitude", "telescope", "aperture",
                     "focal_length", "camera", "gain", "readout_noise", "dark_current", "linearity", "width", "height",
                     "pixel_width", "pixel_height", "filters", "source", "program", "extra_comments"}
        for layout, (name, aperture, focal, gain, noise, filters) in expected.items():
            header = self.headers[layout]
            site = meta.SITES[meta.profile_for(header)["site"]]
            setup = {**meta.metadata(header), "latitude": site["latitude"], "longitude": site["longitude"], "elevation": site["elevation"]}
            equipment = meta.equipment_from_metadata(setup)
            self.assertEqual(set(equipment), liverpool)
            self.assertEqual((equipment["equipment_name"], equipment["aperture"], equipment["focal_length"], equipment["gain"],
                              equipment["readout_noise"], equipment["filters"]), (name, aperture, focal, gain, noise, filters))
            self.assertEqual(equipment["instrument"], "noirlab")
            with self.assertRaisesRegex(ValueError, "site"):
                meta.equipment_from_metadata({**setup, "latitude": 28.76})
            for value in equipment.values():
                self.assertNotRegex(value, r"20\d\dA-|2x2|1x1|smarts")  #no proposal night or binning

    def test_one_equipment_record_per_telescope_and_filter(self):
        header = self.headers["y4kcam-2x2"]
        site = meta.SITES["CTIO"]
        place = {"latitude": site["latitude"], "longitude": site["longitude"], "elevation": site["elevation"]}
        unbinned = {**header, "NLLAYOUT": "y4kcam-1x1", "CCDSUM": "1 1", "NAXIS1": 4058, "NAXIS2": 4064,
                    "FILTERID": "I", "DTPROPID": "other"}
        first = meta.equipment_from_metadata({**meta.metadata(header), **place})
        second = meta.equipment_from_metadata({**meta.metadata(unbinned), **place})
        self.assertEqual(first, second)

    def test_filter_profile_site_and_selection(self):
        class Selection:
            pixel_binning, filter_name, filter_min_nm, filter_max_nm = "2x2", "Cousins I", 721.0, 875.0
            latitude, longitude, elevation = -30.2379, -70.7336, 2713.0

        header = self.headers["soi-563"]
        self.assertTrue(meta.is_noirlab(header))
        self.assertFalse(meta.is_noirlab({**header, "NLLAYOUT": ""}))
        profile = meta.filter_profile(header)
        self.assertEqual({key: profile[key] for key in ("name", "bounds_nm", "source", "archive_filter", "aliases")},
                         {"name": "Cousins I", "bounds_nm": [721.0, 875.0], "source": "https://www.aavso.org/filters",
                          "archive_filter": "s0005 I Bessell", "aliases": ["Cousins I", "I"]})
        self.assertIn("I band", profile["basis"])
        self.assertIsNone(meta.filter_profile({**header, "FILTER": "Cousins R"}))
        self.assertEqual(meta.site(header)["elevation"], 2713)
        self.assertEqual(meta.site(self.headers["ct09m-roi1024"])["latitude"], -30.1697)
        meta.validate_selection(header, Selection())
        for change, message in (({"pixel_binning": "1x1"}, "binning"), ({"filter_name": "Johnson V"}, "filter"),
                                ({"filter_max_nm": 880.0}, "filter"), ({"latitude": -30.1697}, "site"), ({"elevation": None}, "site")):
            selection = Selection()
            for key, value in change.items():
                setattr(selection, key, value)
            with self.assertRaisesRegex(ValueError, message):
                meta.validate_selection(header, selection)

    def test_bounds_are_exotics_standard_bands(self):
        try:
            from exotic.api.filters import fwhm
        except ImportError:
            self.skipTest("EXOTIC is not installed")
        for code, name in meta.BANDS.items():
            entry = next(value for key, value in fwhm.items() if key == name) if isinstance(fwhm, dict) else None
            if entry is None:
                self.skipTest("EXOTIC filter table has another shape")
            self.assertEqual((entry["name"], tuple(float(v) for v in entry["fwhm"])), (code, meta.BOUNDS[code]))


if __name__ == "__main__":
    unittest.main()


class ObservingNoteTests(unittest.TestCase):
    def test_note_names_the_telescope_proposal_and_frames_left_out(self):
        import json, tempfile
        from pathlib import Path
        from app.inspector import noirlab_note
        from app.noirlab import PROVENANCE
        header = json.loads((Path(__file__).with_name("fixtures") / "noirlab" / "transcoded-headers.json").read_text())["ct09m-roi1024"]
        with tempfile.TemporaryDirectory() as directory:
            dataset = Path(directory)
            (dataset / PROVENANCE).write_text(json.dumps({"files": [], "damaged": [{"id": "a" * 32}] * 5}))
            note = noirlab_note(header, dataset)
            self.assertIn("CTIO 0.9 m Tek2K (proposal smarts)", note)
            self.assertIn(" 5 archived science frames could not be decoded from NOIRLab's copy and were left out.", note)
            self.assertIn(meta.ACKNOWLEDGEMENT, note)
            (dataset / PROVENANCE).write_text(json.dumps({"files": []}))
            self.assertNotIn("left out", noirlab_note(header, dataset))
