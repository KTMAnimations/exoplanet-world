"""browser tests on sanitized forms"""
import asyncio
import html
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from playwright.async_api import async_playwright

from app.setup import SETTINGS, confirm_saved_entry, ensure_observing_setup, existing_entries, matching_equipment, setup_for_job


def input_field(name, label, value="", *, field_type="text", required=False, step="any", maxlength=None):
    return (f'<label for="id_{name}">{label}</label>'
            f'<input id="id_{name}" name="{name}" type="{field_type}" '
            f'value="{html.escape(str(value), quote=True)}" '
            f'{"required" if required else ""} ' +
            (f'step="{step}" ' if field_type == "number" and step is not None else "") +
            (f'maxlength="{maxlength}"' if maxlength is not None else "") + '>')


class SetupPortalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch()
        self.page = await self.browser.new_page()
        self.page.set_default_timeout(5000)
        with tempfile.TemporaryDirectory() as directory:
            job_id = uuid4()
            root = Path(directory) / str(job_id)
            root.mkdir()
            (root / "observing-setup.json").write_text(json.dumps({
                "instrument": "micro", "telescope": "Cecilia", "latitude": 31.68,
                "longitude": -110.88, "elevation": 1268, "filter": "CV", "width": 650, "height": 500,
            }))
            self.setup = setup_for_job(Path(directory), job_id)
        self.sites = {}
        self.equipment = {}
        self.posts = []
        self.equipment_visibility_delay = 0
        self.hidden_equipment_reads = 0
        await self.page.route("**/*", self.portal)

    async def asyncTearDown(self):
        await self.browser.close()
        await self.playwright.stop()

    def saved_site(self):
        return {"site_name": self.setup["site_name"], "site_lat": self.setup["latitude"],
                "site_long": self.setup["longitude"], "site_alt": self.setup["altitude"]}

    def saved_equipment(self):
        setup = self.setup
        return {
            "equipment_name": setup["equipment_name"], "observing_type": "EXO",
            "telescope": setup["telescope"], "aperture": setup["aperture"],
            "focal_length": setup["focal_length"], "camera_type": "CCD",
            "imaging_camera": setup["camera"], "gain": setup["gain"],
            "readout_noise": setup["readout_noise"], "dark_current": setup["dark_current"],
            "linearity": setup["linearity"],
            "filter": setup["filters"],
            "comments": (f"NASA Exoplanet Watch; {setup['equipment_name']}; detector "
                         f"{setup['width']} x {setup['height']} pixels; "
                         f"{setup['pixel_width']} x {setup['pixel_height']} microns; filters {setup['filters']}."),
        }

    def selector(self, kind, entries, selected):
        label, name = ("Select Site", "_sites") if kind == "sites" else ("Select Equipment", "_equipment_list")
        path = f"/v2/accounts/settings/{kind}/"
        options = [("", "-- New Site --" if kind == "sites" else "-- New Equipment --")]
        options += [(key, fields["site_name" if kind == "sites" else "equipment_name"]) for key, fields in entries.items()]
        return (f'<label for="id{name}">{label}</label>'
                f'<select id="id{name}" name="{name}" onchange="location.pathname=this.value">' +
                "".join(f'<option value="{path}{key + "/" if key else ""}" '
                        f'{"selected" if key == selected else ""}>{html.escape(text)}</option>'
                        for key, text in options) + "</select>")

    def form(self, kind, entry_id):
        entries = self.sites if kind == "sites" else self.equipment
        fields = entries.get(entry_id, {})
        contents = self.selector(kind, entries, entry_id)
        if kind == "sites":
            for name, label in (("site_name", "Site Name *"), ("site_lat", "Latitude *"),
                                ("site_long", "Longitude *"), ("site_alt", "Altitude (meters) *")):
                contents += input_field(name, label, fields.get(name, ""),
                                        field_type="text" if name == "site_name" else "number", required=True,
                                        step=None if name == "site_alt" else "any")
            contents += '<button type="submit">Save Site</button>'
        else:
            contents += '<fieldset><legend>General Information</legend>'
            contents += input_field("equipment_name", "Equipment name *", fields.get("equipment_name", ""), required=True, maxlength=45)
            contents += '<label for="id_observing_type">Observing type *</label><select id="id_observing_type" name="observing_type">'
            for value, label in (("PHOT", "Stellar Photometry"), ("SPEC", "Stellar Spectroscopy"), ("EXO", "Exoplanet"), ("SOLAR", "Solar")):
                contents += f'<option value="{value}" {"selected" if fields.get("observing_type") == value else ""}>{label}</option>'
            contents += '</select></fieldset><fieldset><legend>Telescope Details</legend>'
            for name, label in (("telescope", "Model"), ("aperture", "Aperture (mm) *"), ("focal_length", "Focal Length (mm) *")):
                contents += input_field(name, label, fields.get(name, ""),
                                        field_type="text" if name == "telescope" else "number", required=name != "telescope")
            contents += '</fieldset><fieldset><legend>Detector Details</legend>'
            contents += '<label for="id_camera_type">Camera type *</label><select id="id_camera_type" name="camera_type"><option value="CCD">CCD</option></select>'
            for name, label in (("imaging_camera", "Model"), ("gain", "Gain"), ("readout_noise", "Readout noise"),
                                ("dark_current", "Dark current"), ("linearity", "Linearity")):
                contents += input_field(name, label, fields.get(name, ""), field_type="text" if name == "imaging_camera" else "number",
                                        step="0.001" if name in {"gain", "readout_noise"} else "0.00001" if name == "dark_current" else None)
            contents += '</fieldset>'
            contents += input_field("filter", "Filter", fields.get("filter", ""), maxlength=100)
            contents += input_field("comments", "Comments", fields.get("comments", ""), maxlength=1023)
            contents += '<button type="submit">Save Equipment</button>'
        return '<!DOCTYPE html><html><body><h2>Observing setup</h2><form method="post">' + contents + '</form></body></html>'

    async def portal(self, route):
        path = urlparse(route.request.url).path
        parts = path.removeprefix("/v2/accounts/settings/").strip("/").split("/")
        if len(parts) not in (1, 2) or parts[0] not in {"sites", "equipment"}:
            await route.abort()
            return
        kind, entry_id = parts[0], parts[1] if len(parts) == 2 else ""
        if route.request.method == "POST":
            fields = {key: values[0] for key, values in parse_qs(route.request.post_data or "").items() if not key.startswith("_")}
            self.posts.append((kind, entry_id, fields))
            #server enforces camera limit
            limits = {"equipment_name": 45, "imaging_camera": 45, "filter": 100, "comments": 1023}
            if kind == "equipment":
                for name, maximum in limits.items():
                    if len(fields.get(name, "")) > maximum:
                        error = ("There were errors in the form. Please correct them and try again. "
                                 f"Ensure this value has at most {maximum} characters (it has {len(fields[name])}).")
                        await route.fulfill(content_type="text/html", body=self.form(kind, entry_id) +
                                            '<ul class="errorlist"><li>' + html.escape(error) + '</li></ul>')
                        return
            entries = self.sites if kind == "sites" else self.equipment
            entry_id = entry_id or str((42 if kind == "sites" else 84) + len(entries))
            entries[entry_id] = fields
            if kind == "equipment":
                self.hidden_equipment_reads = self.equipment_visibility_delay
            #return saved document directly
            await route.fulfill(content_type="text/html", body=self.form(kind, entry_id))
            return
        if kind == "equipment" and self.hidden_equipment_reads > 0:
            self.hidden_equipment_reads -= 1
            saved = self.equipment
            self.equipment = {}
            try:
                await route.fulfill(content_type="text/html", body=self.form(kind, ""))
            finally:
                self.equipment = saved
            return
        #selection is a document navigation
        await asyncio.sleep(0.1)
        await route.fulfill(content_type="text/html", body=self.form(kind, entry_id))

    async def test_url_options_expose_numeric_record_ids(self):
        self.sites["42"] = self.saved_site()
        await self.page.goto(SETTINGS + "sites/")
        entries = await existing_entries(self.page, "sites")
        self.assertEqual([(entry[0], entry[1]) for entry in entries], [("42", "MicroObservatory")])

    async def test_matching_saved_records_are_reused_without_saving(self):
        self.sites["41"] = {**self.saved_site(), "site_name": "Different location", "site_lat": "34.38"}
        self.sites["42"] = self.saved_site()
        self.equipment["84"] = self.saved_equipment()
        updates = []
        completed = []
        result = await ensure_observing_setup(self.page, self.setup, lambda percent, message: updates.append((percent, message)), completed.append)
        self.assertEqual(completed, [f"Verified observing site: {self.setup['site_name']}",
                                     f"Verified equipment: {self.setup['equipment_name']}"])
        self.assertEqual((result["siteId"], result["equipmentId"]), ("42", "84"))
        self.assertEqual(updates, [(26, "Checking coordinates and elevation for MicroObservatory · site 1 of 2"),
                                   (40, "Loading saved equipment from AAVSO"),
                                   (41, f"Checking telescope and camera settings for {self.setup['equipment_name']} · record 1 of 1")])
        self.assertEqual(self.posts, [])

    async def test_repeated_hardware_checks_prefer_verified_ids_but_detect_edits(self):
        self.sites["41"] = {**self.saved_site(), "site_lat": "35.12"}
        self.sites["42"] = self.saved_site()
        self.equipment["83"] = {**self.saved_equipment(), "aperture": "250"}
        self.equipment["84"] = self.saved_equipment()
        reads = []
        self.page.on("request", lambda r: reads.append(r.url))
        for expected_reads in (6, 2):
            reads.clear()
            result = await ensure_observing_setup(self.page, self.setup)
            self.assertEqual((result["siteId"], result["equipmentId"]), ("42", "84"))
            self.assertEqual(len(reads), expected_reads)
        self.assertEqual(reads, [SETTINGS + "sites/42/", SETTINGS + "equipment/84/"])
        #user edits same name entries
        self.sites["41"], self.sites["42"] = self.sites["42"], self.sites["41"]
        self.equipment["83"], self.equipment["84"] = self.equipment["84"], self.equipment["83"]
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertEqual((result["siteId"], result["equipmentId"]), ("41", "83"))
        self.assertEqual(self.posts, [])

    async def test_removed_detail_url_falls_back_to_live_inventory(self):
        self.sites["42"] = self.saved_site()
        self.equipment["84"] = self.saved_equipment()
        await ensure_observing_setup(self.page, self.setup)
        self.equipment["85"] = self.equipment.pop("84")
        await self.page.route(SETTINGS + "equipment/84/", lambda route: route.fulfill(status=404))
        reads = []
        self.page.on("request", lambda req: reads.append(req.url))
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(result["equipmentId"], "85")
        self.assertIn(SETTINGS + "equipment/", reads)
        self.assertEqual(self.posts, [])

    async def test_new_records_survive_reload_and_are_reused_on_retry(self):
        reads = []
        self.page.on("request", lambda r: reads.append(r.url) if r.method == "GET" else None)
        result = await ensure_observing_setup(self.page, self.setup)
        for kind in ("sites", "equipment"):
            #select new then reopen to verify
            self.assertEqual(reads.count(f"{SETTINGS}{kind}/"), 3)
        self.assertEqual((result["siteId"], result["equipmentId"]), ("42", "84"))
        self.assertEqual([(kind, entry_id) for kind, entry_id, _fields in self.posts], [("sites", ""), ("equipment", "")])
        self.assertEqual(self.sites["42"], self.saved_site())
        self.assertEqual(self.equipment["84"], self.saved_equipment())
        await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(len(self.posts), 2, "Retries must not create duplicate sites or equipment")

    async def test_a_new_sign_in_opens_the_records_matched_last_time_and_still_verifies_them(self):
        from app.setup import restore_matches, saved_matches
        #many same named sites elsewhere
        for index in range(3):
            self.sites[str(10 + index)] = {**self.saved_site(), "site_lat": str(10 + index)}
        self.sites["42"] = self.saved_site()
        self.equipment["84"] = self.saved_equipment()
        await ensure_observing_setup(self.page, self.setup)
        hints = json.loads(json.dumps(saved_matches(self.page)))

        async def signed_in_again():
            page = await self.browser.new_page()
            page.set_default_timeout(5000)
            await page.route("**/*", self.portal)
            reads = []
            page.on("request", lambda r: reads.append(r.url.removeprefix(SETTINGS)) if r.method == "GET" else None)
            restore_matches(page, hints)
            return page, reads

        page, reads = await signed_in_again()
        result = await ensure_observing_setup(page, self.setup)
        self.assertEqual((result["siteId"], result["equipmentId"]), ("42", "84"))
        self.assertEqual(reads, ["sites/42/", "equipment/84/"])
        #remembered site moved so fields decide
        self.sites["42"]["site_lat"] = "12.5"
        page, reads = await signed_in_again()
        result = await ensure_observing_setup(page, self.setup)
        self.assertNotEqual(result["siteId"], "42")
        self.assertEqual(self.sites[result["siteId"]], self.saved_site())
        #missing record falls back to list
        del self.equipment["84"]
        page, reads = await signed_in_again()
        result = await ensure_observing_setup(page, self.setup)
        self.assertIn("equipment/", reads)
        self.assertEqual(self.equipment[result["equipmentId"]], self.saved_equipment())

    async def test_saved_equipment_is_rechecked_when_aavso_initially_omits_it(self):
        self.sites["42"] = self.saved_site()
        self.equipment_visibility_delay = 3
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(result["equipmentId"], "84")
        self.assertEqual([(kind, entry_id) for kind, entry_id, _ in self.posts], [("equipment", "")])
        self.assertEqual(len(self.equipment), 1)
        await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(len(self.posts), 1, "Confirmation retries must never repeat the Save")

    async def test_unconfirmed_save_reports_retry_and_reuses_the_record_later(self):
        from app.automation import SubmissionError
        self.sites["42"] = self.saved_site()
        self.equipment_visibility_delay = 3
        with patch("app.setup.SAVED_ENTRY_DELAYS", (0, 0, 0)), \
                self.assertRaisesRegex(SubmissionError, "Could not verify the saved equipment"):
            await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual((await ensure_observing_setup(self.page, self.setup))["equipmentId"], "84")
        self.assertEqual(len(self.posts), 1)

    async def test_reused_id_requires_a_matching_live_configuration(self):
        self.sites["42"] = self.saved_site()
        self.equipment["84"] = {**self.saved_equipment(), "aperture": "9999"}
        await self.page.goto(SETTINGS + "equipment/")
        before = await existing_entries(self.page, "equipment")
        with patch("app.setup.SAVED_ENTRY_DELAYS", (0, 0, 0)):
            self.assertIsNone(await confirm_saved_entry(self.page, "equipment", self.setup, "42", before=before))
            self.equipment["84"] = self.saved_equipment()
            self.assertEqual(await confirm_saved_entry(self.page, "equipment", self.setup, "42", before=before), "84")
        self.assertFalse(self.posts)

    async def test_four_decimal_noise_is_rounded_only_on_the_equipment_form_and_reused(self):
        self.setup.update(readout_noise="9.2589", equipment_name="LCO LSC 1m0a fl15 Sloan i")
        self.sites["42"] = self.saved_site()
        self.equipment["83"] = {**self.saved_equipment(), "readout_noise": "8.76"}
        self.equipment_visibility_delay = 2
        reads = []
        self.page.on("request", lambda req: reads.append(req.url))
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(result["equipmentId"], "85")
        self.assertEqual(self.equipment["85"]["readout_noise"], "9.259")
        self.assertEqual(self.setup["readout_noise"], "9.2589")
        self.assertEqual(reads.count(SETTINGS + "equipment/83/"), 1)
        self.assertEqual((await ensure_observing_setup(self.page, self.setup))["equipmentId"], "85")
        self.assertEqual(len(self.posts), 1)

    async def test_gain_respects_live_precision_without_changing_source(self):
        from app.setup import equipment_fields, fill_form
        self.sites["42"] = self.saved_site()
        self.setup["gain"] = "10.75935"
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(self.equipment[result["equipmentId"]]["gain"], "10.759")
        self.assertEqual(self.setup["gain"], "10.75935")
        self.assertEqual(await ensure_observing_setup(self.page, self.setup), result)
        self.assertEqual(len(self.posts), 1)
        gain = self.page.get_by_label("Gain", exact=True)
        await gain.evaluate("el => el.step = '0.00001'")
        await fill_form(self.page, [spec for spec in equipment_fields(self.setup, "42") if spec.key == "gain"])
        self.assertEqual(await gain.input_value(), "10.75935")

    async def test_filter_control_disappears_after_selecting_exoplanet(self):
        self.sites["42"] = self.saved_site()
        original = self.form

        def changing_form(kind, entry_id):
            document = original(kind, entry_id)
            if kind != "equipment":
                return document
            return document.replace("</body>", """<script>
                const type = document.querySelector('#id_observing_type');
                const filter = document.querySelector('#id_filter');
                const update = () => { filter.hidden = type.value === 'EXO'; };
                type.addEventListener('change', update);
                update();
            </script></body>""")

        self.form = changing_form
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(result["equipmentId"], "84")
        self.assertNotIn("filter", self.equipment["84"])
        self.assertIn("filters " + self.setup["filters"], self.equipment["84"]["comments"])
        self.assertEqual(await ensure_observing_setup(self.page, self.setup), result)
        self.assertEqual(len(self.posts), 1)

    async def test_confirmation_only_reopens_new_sites_and_still_verifies_coordinates(self):
        self.sites["30"] = {**self.saved_site(), "site_lat": "35.12"}
        self.sites["31"] = {**self.saved_site(), "site_name": "Other", "site_long": "-110.4"}
        self.equipment["84"] = self.saved_equipment()
        reads = []
        self.page.on("request", lambda req: reads.append(req.url))
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(result["siteId"], "44")
        for record in ("30", "31", "44"):
            self.assertEqual(reads.count(SETTINGS + "sites/" + record + "/"), 1)
        self.assertEqual(len(self.posts), 1)

    async def test_lco_fractional_altitude_is_rounded_only_for_the_site_form_and_reused(self):
        from app.lco_setup import setup_from_metadata
        from test_lco_setup import metadata
        original = metadata()
        self.setup = setup_from_metadata(original)
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertEqual((result["siteId"], result["equipmentId"]), ("42", "84"))
        self.assertEqual(self.sites["42"]["site_alt"], "3051")
        self.assertEqual(self.sites["42"]["site_lat"], "20.7069")
        self.assertEqual(self.sites["42"]["site_long"], "-156.258")
        self.assertEqual(original["elevation"], 3050.6)
        self.assertEqual(self.setup["altitude"], "3050.6")
        self.assertIn("BANZAI", self.equipment["84"]["comments"])
        await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(len(self.posts), 2, "A rounded altitude must not create duplicate sites on retry")

    async def test_long_lco_configuration_survives_server_limits_and_is_reused(self):
        from app.lco_setup import setup_from_metadata
        from test_lco_setup import metadata
        original = metadata()
        original["lco"]["CONFMODE"] = "MUSCAT_" + "X" * 33
        self.setup = setup_from_metadata(original)
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(result["equipmentId"], "84")
        self.assertLessEqual(len(self.equipment["84"]["equipment_name"]), 45)
        self.assertEqual(self.equipment["84"]["imaging_camera"], "Princeton Instruments Pixis 2048B")
        self.assertIn(original["lco"]["CONFMODE"], self.equipment["84"]["comments"])
        await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(len(self.posts), 2)

    async def test_qhy_setup_keeps_a_different_lco_telescope_site_and_reuses_its_own_records(self):
        from app.lco_setup import setup_from_metadata
        from test_lco_setup import metadata, qhy_metadata
        self.setup = setup_from_metadata(metadata())
        self.sites["41"] = self.saved_site()
        original = self.sites["41"].copy()
        self.setup = setup_from_metadata(qhy_metadata())
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertNotEqual(result["siteId"], "41")
        self.assertEqual(self.sites["41"], original)
        self.assertEqual(self.equipment["84"]["imaging_camera"], "QHY600 CMOS (Sony IMX455)")
        self.assertEqual(self.equipment["84"]["aperture"], "350")
        self.assertIn("9576 x 6388", self.equipment["84"]["comments"])
        await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(len(self.posts), 2)

    async def test_cpt_sq45_creates_and_reuses_site_and_equipment_automatically(self):
        from app.lco_setup import setup_from_metadata
        from test_lco_setup import cpt_qhy_metadata
        self.setup = setup_from_metadata(cpt_qhy_metadata())
        result = await ensure_observing_setup(self.page, self.setup)
        self.assertEqual(self.sites[result["siteId"]]["site_name"], "LCO CPT 0m4b")
        equipment = self.equipment[result["equipmentId"]]
        self.assertIn("sq45", equipment["equipment_name"])
        self.assertEqual(equipment["imaging_camera"], "QHY600 CMOS (Sony IMX455)")
        self.assertEqual(equipment["aperture"], "350")
        self.assertIn("9576 x 6388", equipment["comments"])
        self.assertEqual(await ensure_observing_setup(self.page, self.setup), result)
        self.assertEqual(len(self.posts), 2)

    async def test_missing_geometry_controls_do_not_allow_wrong_persisted_metadata(self):
        self.equipment["84"] = self.saved_equipment()
        for comments in ("", self.saved_equipment()["comments"].replace("650 x 500", "650 x 501"),
                         self.saved_equipment()["comments"].replace("filters CV.", "filters CV1.")):
            self.equipment["84"]["comments"] = comments
            await self.page.goto(SETTINGS + "equipment/")
            self.assertIsNone(await matching_equipment(self.page, self.setup, "42"))
        self.assertEqual(self.posts, [])
