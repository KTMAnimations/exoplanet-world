import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch
import tempfile
import unittest
from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError
from pathlib import Path
from uuid import uuid4

from app.automation import SubmissionError
from app.setup import _signing_in, existing_entries, open_create, open_settings, save_form, settle_form_change, matching_site, matching_equipment, form_option, SetupField, equipment_fields, match_field, numeric_match, saved_entry_id, setup_for_job, confirm_saved_entry


class MatchHintTests(unittest.TestCase):
    def test_matches_survive_a_new_browser_page_and_malformed_hints_are_ignored(self):
        from app.setup import match_key, remember_match, restore_matches, saved_matches, _last_matches, SETTINGS
        setup = {"site_name": "MicroObservatory", "latitude": "31.68", "longitude": "-110.88", "altitude": "1268",
                 "equipment_name": "MicroObservatory (Cecilia)", "aperture": "152", "focal_length": "560", "filters": "CV"}
        first = MagicMock(url=f"{SETTINGS}sites/42/")
        remember_match(first, match_key(setup), "42")
        first.url = f"{SETTINGS}equipment/"
        remember_match(first, match_key(setup, "42"), "84")
        saved = json.loads(json.dumps(saved_matches(first)))
        second = MagicMock()
        restore_matches(second, {**saved, "not json": ["1", True], '["elsewhere", "x"]': ["1", True], '["sites", 5]': ["1", True],
                                 '["sites", "a"]': ["../7", True], '["sites", "b"]': "7", '["sites", "c"]': [7, True], "[]": ["1", True]})
        self.assertEqual(_last_matches[second], {match_key(setup): ("42", True), match_key(setup, "42"): ("84", False)})
        #page match beats saved hint
        remember_match(second, match_key(setup), "43")
        restore_matches(second, saved)
        self.assertEqual(_last_matches[second][match_key(setup)][0], "43")
        self.assertEqual(saved_matches(MagicMock()), {})

    def test_hints_are_private_bound_to_the_account_and_removed_with_it(self):
        import os
        from app import setup_hints
        owner = uuid4()
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXOPLANET_WORLD_AAVSO_SESSION_ROOT": root}):
            self.assertEqual(setup_hints.load(owner, "TEST"), {})
            matches = {f'["sites", "{index}"]': [str(index + 1), True] for index in range(70)}
            setup_hints.save(owner, "TEST", matches)
            self.assertEqual(setup_hints.path(owner).stat().st_mode & 0o777, 0o600)
            self.assertEqual(setup_hints.load(owner, "TEST"), dict(list(matches.items())[-64:]))
            self.assertEqual(setup_hints.load(owner, "OTHER"), {})
            self.assertEqual(setup_hints.load(uuid4(), "TEST"), {})
            self.assertEqual([path.name for path in Path(root).iterdir()], [setup_hints.path(owner).name])
            setup_hints.path(owner).write_text("not json")
            self.assertEqual(setup_hints.load(owner, "TEST"), {})
            setup_hints.delete(owner)
            setup_hints.delete(owner)
            self.assertFalse(setup_hints.path(owner).exists())


class SetupTests(unittest.TestCase):
    def test_uses_uploaded_site_metadata_and_recognized_nasa_hardware(self):
        with tempfile.TemporaryDirectory() as directory:
            job_id = uuid4()
            root = Path(directory) / str(job_id)
            root.mkdir()
            (root / "observing-setup.json").write_text(json.dumps({
                "instrument": "micro", "telescope": "Cecilia", "latitude": 31.68,
                "longitude": -110.88, "elevation": 1268, "filter": "CV", "width": 650, "height": 500,
            }))
            setup = setup_for_job(Path(directory), job_id)
            self.assertEqual(setup["equipment_name"], "MicroObservatory (Cecilia)")
            self.assertEqual(setup["longitude"], "-110.88")
            self.assertEqual(setup["camera"], "KAF-1402ME")
            self.assertEqual(setup["width"], "650")

    def test_does_not_assign_microobservatory_hardware_to_an_unknown_instrument(self):
        with tempfile.TemporaryDirectory() as directory:
            job_id = uuid4()
            root = Path(directory) / str(job_id)
            root.mkdir()
            (root / "observing-setup.json").write_text(json.dumps({"instrument": None}))
            with self.assertRaises(SubmissionError):
                setup_for_job(Path(directory), job_id)

    def test_missing_site_values_are_not_sent_as_none_or_guessed(self):
        for key, value in (("elevation", None), ("latitude", float("nan")), ("longitude", 181)):
            with tempfile.TemporaryDirectory() as directory:
                job_id = uuid4()
                root = Path(directory) / str(job_id)
                root.mkdir()
                metadata = {"instrument": "micro", "latitude": 31.68, "longitude": -110.88, "elevation": 1268, key: value}
                (root / "observing-setup.json").write_text(json.dumps(metadata))
                with self.assertRaises(SubmissionError):
                    setup_for_job(Path(directory), job_id)

    def test_distinguishes_the_two_model_fields_by_their_sections(self):
        fields = [
            {"id": "id_telescope_model", "name": "telescope_model", "label": "Model", "section": "Telescope Details"},
            {"id": "id_camera_model", "name": "camera_model", "label": "Model", "section": "Detector Details"},
        ]
        telescope = match_field(fields, SetupField("telescope", ("telescope details model", "telescope model"), "scope"), set())
        camera = match_field(fields, SetupField("camera", ("detector details model", "camera model"), "camera"), set())
        self.assertEqual(telescope["id"], "id_telescope_model")
        self.assertEqual(camera["id"], "id_camera_model")

    def test_does_not_guess_between_ambiguous_form_fields(self):
        fields = [{"id": "one", "label": "Model"}, {"id": "two", "label": "Model"}]
        self.assertIsNone(match_field(fields, SetupField("camera", ("model",), "camera"), set()))

    def test_select_options_respect_preference_and_reject_ambiguity(self):
        spec = SetupField("observing_type", (), "CCD|Exoplanet", True)
        field = {"options": [{"value": "Exoplanet", "label": "Exoplanet"}, {"value": "CCD", "label": "CCD"}]}
        self.assertEqual(form_option(field, spec)["value"], "CCD")
        field = {"options": [{"value": "c", "label": "CCD observations"}]}
        self.assertEqual(form_option(field, spec)["value"], "c")
        field["options"].append({"value": "d", "label": "CCD imaging"})
        self.assertIsNone(form_option(field, spec))

    def test_site_matching_requires_nearby_coordinates(self):
        self.assertTrue(numeric_match("31.6800", "31.68", 0.02))
        self.assertFalse(numeric_match("34.38", "31.68", 0.02))
        self.assertFalse(numeric_match("", "31.68", 0.02))

    def test_saved_record_ids_are_distinct_from_settings_navigation_values(self):
        for kind in ("sites", "equipment"):
            for value in ("42", f"/v2/accounts/settings/{kind}/42/", f"https://apps.aavso.org/v2/accounts/settings/{kind}/42/"):
                self.assertEqual(saved_entry_id(value, kind), "42")
            for value in ("0", f"/v2/accounts/settings/{kind}/", "https://example.com/v2/accounts/settings/sites/42/",
                          "/v2/accounts/settings/sites/42/?edit=true", "/v2/accounts/settings/profile/42/", "javascript:alert(1)"):
                self.assertIsNone(saved_entry_id(value, kind))


class SetupNavigationTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_direct_site_read_falls_back_to_inventory_with_more_time(self):
        from app.setup import SETTINGS, open_inventory, remember_match, saved_matches
        page = MagicMock()
        key = ("sites", "microobservatory", "31", "-110", "1268")
        page.url = SETTINGS + "sites/42/"
        remember_match(page, key, "42")

        async def goto(_page, url, **kwargs):
            if url.endswith("/42/"):
                raise PlaywrightTimeoutError("slow detail")
            self.assertEqual(url, SETTINGS + "sites/")
            self.assertEqual(kwargs["timeout"], 60_000)
            page.url = url

        with patch("app.setup.goto_aavso", side_effect=goto) as navigate, \
                patch("app.setup.require_aavso_navigation", new_callable=AsyncMock):
            self.assertIsNone(await open_inventory(page, key))
        self.assertEqual(navigate.await_count, 2)
        self.assertEqual(saved_matches(page), {})

    async def test_timeout_during_confirmation_only_retries_the_read(self):
        page = MagicMock()
        page.is_closed.return_value = False
        with patch("app.setup.open_settings", side_effect=[PlaywrightTimeoutError("slow"), None]) as read, \
                patch("app.setup.matching_equipment", new=AsyncMock(return_value="84")), \
                patch("app.setup.asyncio.sleep", new_callable=AsyncMock), \
                patch("app.setup.save_form", new_callable=AsyncMock) as save:
            self.assertEqual(await confirm_saved_entry(page, "equipment", {}, "42"), "84")
        self.assertEqual(read.await_count, 2)
        save.assert_not_awaited()

    async def test_save_timeout_can_only_recover_through_verified_readback(self):
        from app.setup import save_and_verify, UnverifiedSave
        from app.models import SubmissionStatus
        page = MagicMock()
        page.is_closed.return_value = False
        with patch("app.setup.save_form", side_effect=PlaywrightTimeoutError("slow")) as save, \
                patch("app.setup.confirm_saved_entry", return_value="84") as verify:
            self.assertEqual(await save_and_verify(page, "equipment", {}, None, "unknown", site_id="42"), "84")
            save.assert_awaited_once()
            verify.assert_awaited_once()
        error = SubmissionError(SubmissionStatus.SETUP_MISMATCH, "Check Gain")
        with patch("app.setup.save_form", side_effect=error), patch("app.setup.confirm_saved_entry") as verify:
            with self.assertRaisesRegex(UnverifiedSave, "Check Gain"):
                await save_and_verify(page, "equipment", {}, None, "unknown", site_id="42")
            verify.assert_not_awaited()

    async def test_saved_confirmation_is_bounded_and_never_repeats_save(self):
        for kind, matcher in (("sites", "matching_site"), ("equipment", "matching_equipment")):
            with self.subTest(kind=kind), patch("app.setup.open_settings", new_callable=AsyncMock) as open_page, \
                 patch("app.setup." + matcher, new=AsyncMock(return_value=None)) as match, \
                 patch("app.setup.asyncio.sleep", new_callable=AsyncMock) as sleep, \
                 patch("app.setup.save_form", new_callable=AsyncMock) as save:
                self.assertIsNone(await confirm_saved_entry(MagicMock(), kind, {}, "42"))
                self.assertEqual(match.await_count, 7)
                self.assertEqual(open_page.await_count, 7)
                self.assertEqual([call.args[0] for call in sleep.await_args_list], [0.5, 1.5, 4, 8, 16, 30])
                save.assert_not_awaited()

    async def test_site_matching_rejects_nearby_but_different_locations(self):
        setup = {"site_name": "MicroObservatory", "latitude": "31.68", "longitude": "-110.88", "altitude": "1268"}
        fields = [{"id": key, "label": key, "value": setup[key if key != "altitude" else "altitude"]} for key in ("latitude", "longitude", "altitude")]
        with patch("app.setup.existing_entries", new=AsyncMock(return_value=[("42", "site", "")])), patch("app.setup.select_entry", new_callable=AsyncMock), patch("app.setup.read_form_fields", new=AsyncMock(return_value=fields)):
            self.assertEqual(await matching_site(MagicMock(), setup), "42")
            fields[0]["value"] = "31.69"
            self.assertIsNone(await matching_site(MagicMock(), setup))
            fields[0]["value"] = "31.68"
            fields[2]["value"] = "1300"
            self.assertIsNone(await matching_site(MagicMock(), setup))

    async def test_missing_saved_site_fields_stop_before_duplicate_creation(self):
        setup = {"site_name": "MicroObservatory", "latitude": "31.68", "longitude": "-110.88", "altitude": "1268"}
        with patch("app.setup.existing_entries", new=AsyncMock(return_value=[("42", "site", "")])), patch("app.setup.select_entry", new_callable=AsyncMock), patch("app.setup.read_form_fields", new=AsyncMock(return_value=[])):
            with self.assertRaises(SubmissionError):
                await matching_site(MagicMock(), setup)

    async def test_creation_explicitly_selects_new_record_without_saving(self):
        for kind, label, button in (("sites", "-- New Site --", "Save Site"),
                                    ("equipment", "-- New Equipment --", "Save Equipment")):
            page = MagicMock()
            selector = page.get_by_label.return_value
            selector.wait_for = AsyncMock()
            selector.select_option = AsyncMock()
            page.get_by_role.return_value.wait_for = AsyncMock()
            page.get_by_role.return_value.click = AsyncMock()
            async def perform(_page, action, *_args):
                await action()
            with patch("app.setup.settle_form_change", side_effect=perform), \
                    patch("app.setup.open_settings", new_callable=AsyncMock) as reopen:
                await open_create(page, kind)
            reopen.assert_awaited_once_with(page, kind)
            selector.select_option.assert_awaited_once_with(label=label)
            page.get_by_role.assert_called_once_with("button", name=button, exact=True)
            page.get_by_role.return_value.click.assert_not_awaited()

    async def test_saved_entries_come_from_dropdown_without_treating_new_as_existing(self):
        page = MagicMock()
        page.url = "https://apps.aavso.org/v2/accounts/settings/sites/"
        selector = page.get_by_label.return_value
        selector.wait_for = AsyncMock()
        selector.locator.return_value.evaluate_all = AsyncMock(return_value=[
            {"value": "0", "text": "-- New Site --"},
            {"value": "42", "text": "MicroObservatory"},
            {"value": "", "text": "Choose a site"},
        ])
        self.assertEqual(await existing_entries(page, "sites"), [("42", "MicroObservatory", "42")])

    async def test_setup_validation_keeps_the_portal_reason(self):
        page = MagicMock()
        page.get_by_role.return_value.filter.return_value = page.get_by_role.return_value
        page.get_by_role.return_value.count = AsyncMock(return_value=1)
        page.locator.return_value.filter.return_value = page.locator.return_value
        page.locator.return_value.all_inner_texts = AsyncMock(return_value=["Elevation must be a number"])
        page.locator.return_value.count = AsyncMock(return_value=0)
        with patch("app.setup.settle_form_change", new_callable=AsyncMock):
            with self.assertRaises(SubmissionError) as error:
                await save_form(page)
        self.assertIn("Elevation must be a number", error.exception.public_message)
        self.assertNotIn("additional setup value", error.exception.public_message)

    async def test_save_recognizes_current_portal_button_names(self):
        for label in ("Save Site", "Save Equipment"):
            page = MagicMock()
            page.get_by_role.return_value.filter.return_value = page.get_by_role.return_value
            page.get_by_role.return_value.count = AsyncMock(return_value=1)
            page.get_by_role.return_value.click = AsyncMock()
            page.wait_for_load_state = AsyncMock()
            page.wait_for_timeout = AsyncMock()
            page.locator.return_value.all_inner_texts = AsyncMock(return_value=[])
            page.locator.return_value.count = AsyncMock(return_value=0)
            page.locator.return_value.filter.return_value = page.locator.return_value
            async def perform(_page, action, *_args):
                await action()
            with patch("app.setup.settle_form_change", side_effect=perform):
                await save_form(page)
            pattern = page.get_by_role.call_args.kwargs["name"]
            self.assertIsNotNone(pattern.fullmatch(label))
            self.assertIsNone(pattern.fullmatch("Delete Site"))
            page.get_by_role.return_value.click.assert_awaited_once()

    async def test_form_selection_waits_for_request_completion_and_updated_values(self):
        page = MagicMock()
        page.url = "https://apps.aavso.org/v2/accounts/settings/sites/"
        page.wait_for_load_state = AsyncMock()
        page.get_by_label.return_value.input_value = AsyncMock(return_value="42")
        handlers = {}
        page.on.side_effect = lambda name, fn: handlers.__setitem__(name, fn)
        request = MagicMock(resource_type="xhr", url=page.url, frame=page.main_frame)
        fields = [{"id": "latitude", "value": "old"}]
        count = 0
        async def complete_request():
            await asyncio.sleep(0.3)
            fields[0]["value"] = "31.68"
            handlers["requestfinished"](request)
        async def action():
            handlers["request"](request)
            asyncio.create_task(complete_request())
        async def snapshot(_page):
            nonlocal count
            count += 1
            self.assertEqual(fields[0]["value"], "31.68")
            return fields
        with patch("app.setup.read_form_fields", side_effect=snapshot):
            await settle_form_change(page, action, "sites", "42")
        self.assertGreaterEqual(count, 6)
        self.assertEqual(fields[0]["value"], "31.68")
        self.assertEqual(page.remove_listener.call_count, 4)

    async def test_failed_save_request_cannot_be_treated_as_confirmation(self):
        page = MagicMock()
        page.url = "https://apps.aavso.org/v2/accounts/settings/sites/"
        page.wait_for_load_state = AsyncMock()
        handlers = {}
        page.on.side_effect = lambda name, fn: handlers.__setitem__(name, fn)
        request = MagicMock(resource_type="xhr", url=page.url, frame=page.main_frame)
        async def action():
            handlers["request"](request)
            handlers["response"](MagicMock(request=request, status=500))
            handlers["requestfinished"](request)
        with self.assertRaises(SubmissionError):
            await settle_form_change(page, action)
        self.assertEqual(page.remove_listener.call_count, 4)

    def outdated_setup(self):
        from test_lco_setup import cpt_qhy_metadata
        from app.lco_setup import setup_from_metadata
        m = cpt_qhy_metadata()
        m.update(filter="Astrodon ExoPlanet-BB")
        m["lco"].update(SITEID="tfn", TELID="0m4a", INSTRUME="sq32", FILTER="Astrodon-Exo", RDNOISE=3.18)
        return setup_from_metadata(m)

    def equipment_form(self, setup, comments):
        values = {field.key: field.value for field in equipment_fields(setup, "42")}
        return [{"id": "name", "label": "Equipment name", "value": setup["equipment_name"], "tag": "input"},
                {"id": "aperture", "label": "Aperture (mm)", "value": setup["aperture"], "tag": "input"},
                {"id": "focal", "label": "Focal Length (mm)", "value": setup["focal_length"], "tag": "input"},
                {"id": "telescope", "label": "Telescope model", "value": setup["telescope"], "tag": "input"},
                {"id": "camera", "label": "Camera model", "value": setup["camera"], "tag": "input"},
                {"id": "gain", "label": "Gain", "value": setup["gain"], "tag": "input"},
                {"id": "noise", "label": "Readout noise", "value": setup["readout_noise"], "tag": "input"},
                {"id": "comments", "label": "Comments", "value": comments, "tag": "textarea"},
                {"id": "observing", "label": "Observing type", "value": "Exoplanet", "tag": "select",
                 "options": [{"value": "Exoplanet", "label": "Exoplanet"}]},
                {"id": "camera_type", "label": "Camera type", "value": "CCD", "tag": "select",
                 "options": [{"value": "CCD", "label": "CCD"}]}], values["comments"]

    async def test_an_app_written_over_long_description_is_repaired_in_place(self):
        from app.setup import ensure_observing_setup, previous_equipment_description
        setup = self.outdated_setup()
        previous = previous_equipment_description(setup)
        self.assertGreater(len(previous), 509)
        form, current = self.equipment_form(setup, previous)
        saved = {}
        async def read(_page):
            return form
        async def fill(_page, specs):
            saved.update({spec.key: spec.value for spec in specs})
            form[7]["value"] = saved.get("comments", form[7]["value"])
        with patch("app.setup.open_settings", new_callable=AsyncMock), \
             patch("app.setup.matching_site", new=AsyncMock(return_value="42")), \
             patch("app.setup.existing_entries", new=AsyncMock(return_value=[("6662", setup["equipment_name"], "/v2/accounts/settings/equipment/6662/")])), \
             patch("app.setup.select_entry", new_callable=AsyncMock) as select, \
             patch("app.setup.read_form_fields", side_effect=read), \
             patch("app.setup.fill_form", side_effect=fill), \
             patch("app.setup.save_form", new_callable=AsyncMock) as save, \
             patch("app.setup.open_create", new_callable=AsyncMock) as create:
            result = await ensure_observing_setup(MagicMock(), setup)
        self.assertEqual(result["equipmentId"], "6662")
        self.assertEqual(saved, {"comments": current}, "Only the description is rewritten")
        save.assert_awaited_once()
        create.assert_not_awaited()
        self.assertIn(("6662", "/v2/accounts/settings/equipment/6662/"), [call.args[2:4] for call in select.await_args_list])

    async def test_observer_edited_or_compliant_descriptions_are_never_rewritten(self):
        setup = self.outdated_setup()
        from app.setup import previous_equipment_description
        for comments, expected, repairs in ((previous_equipment_description(setup) + " My own note.", None, []),
                                             (None, "6662", [])):
            form, current = self.equipment_form(setup, comments)
            if comments is None:
                form[7]["value"] = current
            outdated = []
            with patch("app.setup.existing_entries", new=AsyncMock(return_value=[("6662", setup["equipment_name"], "")])), \
                 patch("app.setup.select_entry", new_callable=AsyncMock), patch("app.setup.read_form_fields", new=AsyncMock(return_value=form)):
                self.assertEqual(await matching_equipment(MagicMock(), setup, "42", outdated), expected)
            self.assertEqual(outdated, repairs)

    async def test_other_microobservatory_telescope_is_never_rewritten(self):
        page = MagicMock()
        setup = {"equipment_name": "MicroObservatory (Cecilia)", "instrument": "micro"}
        with patch("app.setup.existing_entries", new=AsyncMock(return_value=[("1", "MicroObservatory (Ben)", "")])), patch("app.setup.select_entry", new_callable=AsyncMock) as select:
            self.assertIsNone(await matching_equipment(page, setup, "42"))
            select.assert_not_awaited()

    async def test_portal_login_redirect_is_not_reported_as_missing_add_control(self):
        page = MagicMock()
        page.url = "https://apps.aavso.org/v2/accounts/auth0/login/?next=sites"
        page.goto = AsyncMock()
        page.wait_for_url = AsyncMock(side_effect=PlaywrightError("Timeout 12000ms exceeded."))
        with patch("app.setup.require_aavso_navigation", new_callable=AsyncMock):
            with self.assertRaises(SubmissionError) as error:
                await open_settings(page, "sites")
        self.assertIn("session expired", str(error.exception))
        page.wait_for_url.assert_awaited_once()

    async def test_a_sign_in_redirect_that_finishes_at_the_settings_page_is_not_an_expired_session(self):
        page = MagicMock()
        page.url = "https://apps.aavso.org/v2/accounts/auth0/login/?next=sites"
        page.goto = AsyncMock()
        async def settle(settled, **_):
            self.assertTrue(_signing_in(page.url))
            page.url = "https://apps.aavso.org/v2/accounts/settings/sites/"
            self.assertTrue(settled(page.url))
        page.wait_for_url = AsyncMock(side_effect=settle)
        with patch("app.setup.require_aavso_navigation", new_callable=AsyncMock):
            await open_settings(page, "sites")
        page.wait_for_url.assert_awaited_once()
        #direct page never waits
        page.wait_for_url.reset_mock()
        await_free = MagicMock(); await_free.url = "https://apps.aavso.org/v2/accounts/settings/equipment/"; await_free.goto = AsyncMock()
        await_free.wait_for_url = AsyncMock()
        with patch("app.setup.require_aavso_navigation", new_callable=AsyncMock):
            await open_settings(await_free, "equipment")
        await_free.wait_for_url.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
