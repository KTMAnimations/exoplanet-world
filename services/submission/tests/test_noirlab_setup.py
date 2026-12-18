import json
from pathlib import Path
import tempfile
import unittest

from app.automation import SubmissionError
from app.noirlab_setup import _profiles, setup_from_metadata, validate_report

# Headers written by the worker's NOIRLab importer for real archive frames.
HEADERS = json.loads((Path(__file__).resolve().parents[2] / "worker/tests/fixtures/noirlab/transcoded-headers.json").read_text())


def setup(layout):
    header = HEADERS[layout]
    site = _profiles.SITES[_profiles.profile_for(header)["site"]]
    return {**_profiles.metadata(header), "latitude": site["latitude"], "longitude": site["longitude"], "elevation": site["elevation"]}


def report(code, description, written=None):
    passband = [{"band": "Short", "unit": "nm", "units": "nm", "value": "721.0"}, {"band": "Long", "units": "nm", "value": "875.0"}]
    return (f"#TYPE=EXOPLANET\n#FILTER={written or code}\n"
            f"#FILTER-XC={json.dumps({'name': code, 'desc': description, 'fwhm': passband})}\n#NOTES=Example\n")


class NoirlabSubmissionTests(unittest.TestCase):
    def test_equipment_is_one_record_per_telescope_and_filter(self):
        equipment = setup_from_metadata(setup("ct09m-roi1024"))
        self.assertEqual(equipment["equipment_name"], "CTIO 0.9 m Tek2K Cousins R")
        self.assertEqual((equipment["aperture"], equipment["camera"], equipment["filters"]), ("900", "CFCCD Tek2K", "Cousins R"))
        self.assertEqual(equipment["site_name"], "Cerro Tololo (CTIO)")
        equipment = setup_from_metadata(setup("soi-563"))
        self.assertEqual((equipment["equipment_name"], equipment["site_name"], equipment["altitude"]),
                         ("SOAR 4.1 m SOI Cousins I", "Cerro Pachón (SOAR)", "2713"))
        self.assertNotIn("2008B", json.dumps(equipment))

    def test_wrong_site_or_filter_is_a_setup_mismatch(self):
        with self.assertRaises(SubmissionError):
            setup_from_metadata({**setup("y4kcam-2x2"), "latitude": 28.7624})
        changed = setup("y4kcam-2x2")
        changed["noirlab"]["FILTERID"] = "b"
        with self.assertRaises(SubmissionError):
            setup_from_metadata(changed)

    def test_report_must_name_the_verified_standard_band(self):
        metadata = setup("y4kcam-2x2")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.txt"
            path.write_text(report("I", "Cousins I"))
            validate_report(metadata, path)
            for text in (report("R", "Cousins R"), report("I", "Johnson I"), report("N/A", "Custom", "N/A"), "#FILTER=I\n"):
                path.write_text(text)
                with self.assertRaisesRegex(SubmissionError, "Cousins I"):
                    validate_report(metadata, path)


if __name__ == "__main__":
    unittest.main()
