import json
from unittest.mock import AsyncMock, MagicMock, patch
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from app.automation import SubmissionError
from app.setup import existing_entries, open_create, open_settings, save_form, SetupField, equipment_fields, match_field, numeric_match, setup_for_job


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

    def test_site_matching_requires_nearby_coordinates(self):
        self.assertTrue(numeric_match("31.6800", "31.68", 0.02))
        self.assertFalse(numeric_match("34.38", "31.68", 0.02))
        self.assertFalse(numeric_match("", "31.68", 0.02))


class SetupNavigationTests(unittest.IsolatedAsyncioTestCase):
    async def test_creation_explicitly_selects_new_record_without_saving(self):
        for kind, label, button in (("sites", "-- New Site --", "Save Site"),
                                    ("equipment", "-- New Equipment --", "Save Equipment")):
            page = MagicMock()
            selector = page.get_by_label.return_value
            selector.wait_for = AsyncMock()
            selector.select_option = AsyncMock()
            page.get_by_role.return_value.wait_for = AsyncMock()
            page.get_by_role.return_value.click = AsyncMock()
            await open_create(page, kind)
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
        self.assertEqual(await existing_entries(page, "sites"), [("42", "MicroObservatory", page.url)])

    async def test_save_recognizes_current_portal_button_names(self):
        for label in ("Save Site", "Save Equipment"):
            page = MagicMock()
            page.get_by_role.return_value.count = AsyncMock(return_value=1)
            page.get_by_role.return_value.first.click = AsyncMock()
            page.wait_for_load_state = AsyncMock()
            page.wait_for_timeout = AsyncMock()
            page.locator.return_value.all_inner_texts = AsyncMock(return_value=[])
            page.locator.return_value.count = AsyncMock(return_value=0)
            await save_form(page)
            pattern = page.get_by_role.call_args.kwargs["name"]
            self.assertIsNotNone(pattern.fullmatch(label))
            self.assertIsNone(pattern.fullmatch("Delete Site"))
            page.get_by_role.return_value.first.click.assert_awaited_once()

    async def test_portal_login_redirect_is_not_reported_as_missing_add_control(self):
        page = MagicMock()
        page.url = "https://apps.aavso.org/v2/accounts/auth0/login/?next=sites"
        page.goto = AsyncMock()
        with patch("app.setup.require_aavso_navigation", new_callable=AsyncMock):
            with self.assertRaises(SubmissionError) as error:
                await open_settings(page, "sites")
        self.assertIn("session expired", str(error.exception))


if __name__ == "__main__":
    unittest.main()
