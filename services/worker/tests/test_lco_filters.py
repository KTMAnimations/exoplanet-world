import ast
import importlib.util
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.lco_filters import CATALOG, INSTRUMENTS, filter_profile
from app.observation_settings import settings_from_header, SETTINGS_VERSION
from app.reduction_filters import exotic_filter, standard_passbands


EXPECTED = {"B": (391.6, 480.6), "V": (502.8, 586.8), "R": (561.7, 719.7), "I": (721., 875.),
            "U": (325., 375.), "up": (321.8, 386.8), "gp": (402.5, 551.5), "rp": (553.1, 693.1),
            "ip": (697.5, 827.5), "zs": (826., 920.), "Y": (946.4, 1054.4), "w": (404.2, 845.8),
            "Astrodon-Exo": (500., 1000.), "H-Alpha": (654.25, 660.75), "OIII": (498.25, 504.75), "SII": (671.25, 677.75)}
NARROW = {"g_narrow": (489.5, 540.5), "Na_D": (586., 592.2), "i_narrow": (776., 808.), "z_narrow": (846.5, 889.5)}


def header(code, family="qhy"):
    return {"ORIGIN": "LCOGT", "SITEID": "ogg" if family == "qhy" else "lsc", "TELID": "0m4c" if family == "qhy" else "1m0a",
            "INSTRUME": "sq30" if family == "qhy" else "fa15", "FILTER": code}


class LcoFilterAuditTests(unittest.TestCase):
    def test_worker_and_submission_use_identical_audited_definitions_and_resolver(self):
        services = Path(__file__).resolve().parents[2]
        for name in ("lco-filters.json", "lco_filters.py"):
            self.assertEqual((services / "worker/app" / name).read_bytes(), (services / "submission/app" / name).read_bytes())
        from exotic.api.filters import fwhm
        for row in CATALOG["filters"]:
            if row.get("standard"):
                self.assertEqual(row["bounds_nm"], list(map(float, fwhm[row["standard"]]["fwhm"])))
            for alias in row["aliases"]:
                resolved = filter_profile(header(alias))
                self.assertEqual(resolved["name"], row["name"])
                self.assertEqual(resolved["bounds_nm"], row["bounds_nm"])

    def test_every_current_public_imaging_filter_is_classified_and_autofill_has_provenance(self):
        inventory = json.loads((Path(__file__).parent / "fixtures/lco-filter-inventory.json").read_text())
        seen = set()
        for instrument, filters in inventory["instruments"].items():
            for optical in filters:
                code = optical["code"]
                h = header(code, "qhy" if "QHY" in instrument else "sinistro")
                with self.subTest(instrument=instrument, filter=code):
                    seen.add(code)
                    profile = filter_profile(h)
                    settings, sources, _ = settings_from_header(fits.Header(h))
                    if code in CATALOG["manual_elements"]:
                        self.assertIsNone(profile)
                        self.assertIsNone(settings["filter_min_nm"])
                        self.assertEqual(sources["filter_name"]["kind"], "missing")
                    else:
                        self.assertIsNotNone(profile, "A new provider filter needs an explicit audit decision")
                        self.assertEqual(tuple(profile["bounds_nm"]), EXPECTED[code])
                        self.assertEqual((settings["filter_min_nm"], settings["filter_max_nm"]), EXPECTED[code])
                        self.assertIn(code, sources["filter_name"]["aliases"])
                        self.assertTrue(sources["filter_min_nm"]["url"].startswith("https://"))
        self.assertEqual(seen, set(EXPECTED) | {"opaque", "150um-Pinhole", "400um-Pinhole", "CN"})

    def test_all_muscat_channels_and_narrowbands_require_the_correct_camera(self):
        narrow_for = {"g": "g_narrow", "r": "Na_D", "i": "i_narrow", "zs": "z_narrow"}
        broad_for = {"g": "gp", "r": "rp", "i": "ip", "zs": "zs"}
        for site, cameras in INSTRUMENTS["muscat_cameras"].items():
            for camera, channel in cameras.items():
                for code in (broad_for[channel], narrow_for[channel]):
                    h = {"ORIGIN": "LCOGT", "SITEID": site, "TELID": "2m0a", "INSTRUME": camera, "FILTER": code}
                    with self.subTest(site=site, camera=camera, filter=code):
                        self.assertEqual(tuple(filter_profile(h)["bounds_nm"]), (EXPECTED | NARROW)[code])
                        for wrong in NARROW.keys() - {narrow_for[channel]}:
                            self.assertIsNone(filter_profile({**h, "FILTER": wrong}))
                        if code in EXPECTED:
                            diffused = filter_profile({**h, "FILTER": code + "*diffuser"})
                            self.assertEqual(diffused["bounds_nm"], filter_profile(h)["bounds_nm"])
        self.assertIsNotNone(filter_profile({"ORIGIN": "LCOGT", "SITEID": "ogg", "TELID": "2m0a", "INSTRUME": "ep01", "FILTER": "zs*diffuser"}))

    def test_a_muscat_camera_the_table_does_not_list_takes_its_passband_from_its_filter(self):
        # coj ep10 stood in for ep09 in 2024-25; a future replacement gets another new ID.
        for site, camera in (("coj", "ep10"), ("ogg", "ep11"), ("coj", "ep42")):
            base = {"ORIGIN": "LCOGT", "SITEID": site, "TELID": "2m0a", "INSTRUME": camera}
            for code, bounds in (EXPECTED | NARROW).items():
                if code not in {"gp", "rp", "ip", "zs", *NARROW}:
                    continue
                with self.subTest(camera=camera, filter=code):
                    self.assertEqual(tuple(filter_profile({**base, "FILTER": code})["bounds_nm"]), bounds)
            self.assertEqual(filter_profile({**base, "FILTER": "zs*diffuser"})["bounds_nm"], filter_profile({**base, "FILTER": "zs"})["bounds_nm"])
            # A filter name nobody documents stays unassigned.
            self.assertIsNone(filter_profile({**base, "FILTER": "made-up"}))
            self.assertNotIn(camera, INSTRUMENTS["muscat_cameras"][site])
        # A listed camera stays strict, and the rule does not reach other telescopes or camera families.
        self.assertIsNone(filter_profile({"ORIGIN": "LCOGT", "SITEID": "coj", "TELID": "2m0a", "INSTRUME": "ep09", "FILTER": "g_narrow"}))
        self.assertIsNone(filter_profile({"ORIGIN": "LCOGT", "SITEID": "coj", "TELID": "1m0a", "INSTRUME": "ep10", "FILTER": "z_narrow"}))
        self.assertIsNone(filter_profile({"ORIGIN": "LCOGT", "SITEID": "coj", "TELID": "2m0a", "INSTRUME": "fa12", "FILTER": "z_narrow"}))
        self.assertIsNone(filter_profile({"ORIGIN": "LCOGT", "SITEID": "elp", "TELID": "2m0a", "INSTRUME": "ep10", "FILTER": "z_narrow"}))

    def test_a_replacement_muscat_camera_gets_an_equipment_profile_that_names_no_detector_model(self):
        from app.lco_equipment import setup_from_metadata
        header = {"ORIGIN": "LCOGT", "SITEID": "coj", "TELID": "2m0a", "INSTRUME": "ep10", "FILTER": "z_narrow", "CCDSUM": "1 1",
                  "PIXSCALE": 0.267, "GAIN": 1.0, "RDNOISE": 18.0, "CONFMODE": "MUSCAT_FAST"}
        metadata = {"instrument": "lco", "lco": header, "latitude": -31.27, "longitude": 149.07, "elevation": 1130, "width": 2048, "height": 2048, "filter": "z_narrow"}
        setup = setup_from_metadata(metadata)
        self.assertEqual(setup["camera"], "MuSCAT4 zs-channel camera (ep10)")
        self.assertLessEqual(len(setup["camera"]), 45)
        self.assertEqual((setup["aperture"], setup["width"], setup["height"], setup["pixel_width"]), ("2000", "2048", "2048", "13.5"))
        self.assertIn("publishes no detector model for ep10", setup["extra_comments"])
        # The listed z camera keeps its documented model and gets no such note.
        listed = setup_from_metadata({**metadata, "lco": {**header, "INSTRUME": "ep09"}})
        self.assertEqual(listed["camera"], "Princeton Instruments Sophia 2048BR")
        self.assertNotIn("publishes no detector model", listed["extra_comments"])
        self.assertEqual(listed["focal_length"], setup["focal_length"])
        # The inference rests on the unchanged image scale: a different scale is refused.
        with self.assertRaises(ValueError):
            setup_from_metadata({**metadata, "lco": {**header, "PIXSCALE": 0.4}})
        # No MuSCAT filter, no channel, no profile.
        with self.assertRaises(ValueError):
            setup_from_metadata({**metadata, "filter": "V", "lco": {**header, "FILTER": "V"}})

    def test_unknown_and_ambiguous_elements_never_inherit_a_similar_standard(self):
        for code in ("v", "b", "u", "zp", "clear", "gp*R", "unknown", *NARROW):
            with self.subTest(filter=code):
                self.assertIsNone(filter_profile(header(code)))
        for code in ("H-Alpha", "OIII", "SII"):
            self.assertIsNone(filter_profile(header(code, "sinistro")))
        self.assertIsNone(filter_profile({**header("V"), "ORIGIN": "OTHER"}))
        self.assertIsNone(filter_profile({**header("gp*diffuser"), "INSTRUME": "unknown"}))

    def test_qhy_narrowbands_follow_the_documented_family_after_camera_replacements(self):
        for site, camera in (("cpt", "sq45"), ("cpt", "sq42"), ("coj", "sq38"),
                             ("ogg", "sq35"), ("elp", "sq46"), ("cpt", "sq99")):
            for code in ("H-Alpha", "OIII", "SII"):
                h = {**header(code), "SITEID": site, "TELID": "0m4b", "INSTRUME": camera}
                with self.subTest(site=site, camera=camera, code=code):
                    profile = filter_profile(h)
                    self.assertEqual(tuple(profile["bounds_nm"]), EXPECTED[code])
                    self.assertTrue(profile["strict"])
                    self.assertIsNone(filter_profile({**h, "TELID": "1m0a"}))
                    self.assertIsNone(filter_profile({**h, "INSTRUME": camera + "extra"}))

    def test_old_cached_reviews_refresh_all_passbands_without_changing_frames_or_files(self):
        from app.inspector import refresh_review_settings
        with tempfile.TemporaryDirectory() as directory:
            dataset = Path(directory)
            for code, expected in EXPECTED.items():
                fits.writeto(dataset / "original.fits", np.ones((2, 2)), fits.Header(header(code)), overwrite=True)
                original = (dataset / "original.fits").read_bytes()
                frames = [{"path": "original.fits", "error": None}]
                review = {"frames": frames, "settings_version": 4, "settings": {"filter_name": code, "filter_min_nm": None, "filter_max_nm": None}}
                refreshed = refresh_review_settings(dataset, review)
                self.assertEqual(refreshed["settings_version"], SETTINGS_VERSION)
                self.assertIs(refreshed["frames"], frames)
                self.assertEqual(tuple(refreshed["settings"][key] for key in ("filter_min_nm", "filter_max_nm")), expected)
                self.assertEqual((dataset / "original.fits").read_bytes(), original)
                self.assertIsNone(review["settings"]["filter_min_nm"])

    def test_actual_pinned_exotic_uses_the_expected_band_for_every_autofilled_profile(self):
        from exotic.api.ld import LimbDarkening, ld_re_punct_p
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        names = {"nonlinear_ld", "check_all_standard_filters", "custom_range"}
        tree = ast.parse(source.read_text())
        helpers = ast.Module(body=[node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names], type_ignores=[])
        namespace = {"LimbDarkening": LimbDarkening, "re": re, "ld_re_punct_p": ld_re_punct_p,
                     "user_input": lambda *args, **kwargs: self.fail("Unexpected native filter prompt")}
        exec(compile(helpers, str(source), "exec"), namespace)
        profiles = [filter_profile(header(code)) for code in EXPECTED]
        from app.liverpool_metadata import filter_profile as liverpool_filter_profile
        for name in ("rise-2013-header.json", "rise-2021-published-header.json", "rise-2025-header.json"):
            profiles.append(liverpool_filter_profile(json.loads((Path(__file__).with_name("fixtures") / name).read_text())["header"]))
        for camera, code in (("ep04", "g_narrow"), ("ep02", "Na_D"), ("ep03", "i_narrow"), ("ep05", "z_narrow")):
            profiles.append(filter_profile({"ORIGIN": "LCOGT", "SITEID": "ogg", "TELID": "2m0a", "INSTRUME": camera, "FILTER": code}))
        choices = [(profile["name"], *profile["bounds_nm"]) for profile in profiles]
        choices += [("v", 380, 386), ("V", 510, 580), ("LCO SDSS u'", 330, 370)]
        for name, low, high in choices:
            with self.subTest(name=name, bounds=(low, high)):
                ld = LimbDarkening({})
                info = {"filter": exotic_filter(name, low, high)[0], "wl_min": low, "wl_max": high}
                with patch.object(ld, "calculate_ld"), patch("builtins.input", side_effect=AssertionError("Unexpected filter prompt")):
                    namespace["nonlinear_ld"](ld, info)
                self.assertEqual((ld.wl_min, ld.wl_max), (low, high))

    def test_dropdown_only_offers_finite_ordered_exotic_passbands(self):
        self.assertTrue(standard_passbands())
        self.assertNotIn("Stromgren Hbn", standard_passbands(), "The pinned table has reversed bounds for this unrelated filter")
        for low, high in standard_passbands().values():
            self.assertTrue(200 <= low < high <= 4000)

    def test_custom_bounds_outside_exotic_supported_range_fail_before_reduction(self):
        from app.models import ReductionSelection
        from pydantic import ValidationError
        base = dict(reference_frame="a.fits", target=[1, 2], comparisons=[[3, 4]], planet_name="HAT-P-32 b",
                    pixel_binning="1x1", filter_name="Custom", latitude=0, longitude=0, elevation=0)
        for low, high in ((199, 600), (500, 4001), (600, 500), (500, None), (float("nan"), 600)):
            with self.subTest(bounds=(low, high)), self.assertRaises(ValidationError):
                ReductionSelection(**base, filter_min_nm=low, filter_max_nm=high)
