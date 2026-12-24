import json
from pathlib import Path
import tempfile
import unittest

from app.automation import SubmissionError
from app.eso_setup import _profiles, setup_from_metadata, validate_report
from app.setup import COMMENTS_LIMIT, equipment_description

# Public ESO frame SPECU3.2021-07-06T22:47:37.070, shared with the worker tests
# without importing the worker's app package.
FIXTURE = Path(__file__).resolve().parents[2] / "worker/tests/fixtures/eso/headers.json"
SITE = {"latitude": -24.6161111111, "longitude": -70.3905555556, "elevation": 2482}


def report(directory, code, desc, bounds, written=None):
    path = Path(directory) / "AAVSO.txt"
    path.write_text(f"#TYPE=EXOPLANET\n#FILTER={written or code}\n#FILTER-XC=" + json.dumps(
        {"name": code, "desc": desc, "fwhm": [{"value": str(value), "units": "nm"} for value in bounds]}) + "\n")
    return path


class SpeculoosSubmissionTests(unittest.TestCase):
    def setUp(self):
        header = json.loads(FIXTURE.read_text())["headers"]["science"]
        stored = {**header, "NAXIS2": 2048, "RAWSEC": _profiles.RAW_SECTION}
        self.metadata = {**_profiles.metadata(stored), **SITE}

    def test_equipment_comes_from_the_original_telescope_and_filter(self):
        setup = setup_from_metadata(self.metadata)
        self.assertEqual(setup["equipment_name"], "SPECULOOS-South Ganymede SR")
        self.assertEqual((setup["site_name"], setup["telescope"], setup["camera"]),
                         ("SPECULOOS-South Observatory (Paranal)", "SPECULOOS-South Ganymede", "Andor iKon-L 936"))
        description = equipment_description(setup)
        self.assertLessEqual(len(description), COMMENTS_LIMIT)
        self.assertTrue(description.startswith("Public ESO archive data; calibrated with the archive's bias, dark and flat frames; "))
        self.assertNotIn("0107", description)
        for change in ({"FILTER": "Exo"}, {"TELESCOP": "SPECULOOS-IO"}, {"XBINNING": 2}):
            with self.subTest(change=change), self.assertRaises(SubmissionError):
                setup_from_metadata({**self.metadata, "eso": {**self.metadata["eso"], **change}})
        with self.assertRaises(SubmissionError):
            setup_from_metadata({**self.metadata, "latitude": 28.7624})

    def test_report_must_use_the_aavso_sloan_band_and_exotic_passband(self):
        with tempfile.TemporaryDirectory() as directory:
            validate_report(self.metadata, report(directory, "SR", "Sloan r", [553.1, 693.1]))
            for code, desc, bounds, written in (("N/A", "Custom", [553.1, 693.1], None), ("SR", "Sloan r", [553.1, 700.], None),
                                                ("SI", "Sloan i", [697.5, 827.5], None), ("SR", "Sloan r", [553.1, float("nan")], None),
                                                ("SR", "Sloan r", [553.1, 693.1], "N/A")):
                with self.subTest(code=code, bounds=bounds, written=written), self.assertRaises(SubmissionError):
                    validate_report(self.metadata, report(directory, code, desc, bounds, written))
            path = Path(directory) / "AAVSO.txt"
            path.write_text("#TYPE=EXOPLANET\n")
            with self.assertRaises(SubmissionError):
                validate_report(self.metadata, path)
            unverified = {**self.metadata, "eso": {**self.metadata["eso"], "FILTER": "Exo"}}
            with self.assertRaises(SubmissionError):
                validate_report(unverified, report(directory, "SR", "Sloan r", [553.1, 693.1]))
            # I+z goes in EXOTIC's custom form with the reviewed passband, and nothing else.
            iz = {**self.metadata, "eso": {**self.metadata["eso"], "FILTER": "I+z"}}
            validate_report(iz, report(directory, "N/A", "Custom", [727.1, 968.4]))
            self.assertEqual(setup_from_metadata(iz)["equipment_name"], "SPECULOOS-South Ganymede I+z")
            for code, desc, bounds in (("N/A", "Custom", [727.1, 940.3]), ("N/A", "SPECULOOS I+z", [727.1, 968.4]),
                                       ("SI", "Sloan i", [727.1, 968.4]), ("SR", "Sloan r", [553.1, 693.1])):
                with self.subTest(code=code, desc=desc, bounds=bounds), self.assertRaises(SubmissionError):
                    validate_report(iz, report(directory, code, desc, bounds))


if __name__ == "__main__":
    unittest.main()
