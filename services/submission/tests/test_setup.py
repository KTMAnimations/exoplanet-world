import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from app.automation import SubmissionError
from app.setup import SetupField, equipment_fields, match_field, numeric_match, setup_for_job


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


if __name__ == "__main__":
    unittest.main()
