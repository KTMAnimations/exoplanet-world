import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from app.aavso_filters import accepted, compatible_report
from app.reduction_filters import exotic_filter, standard_passbands

ASTRODON = '#FILTER-XC={"name": "CBB", "desc": "Astrodon ExoPlanet-BB", "fwhm": [{"value": "500.0", "units": "nm"}, {"value": "1000.0", "units": "nm"}]}'


def report(filter_line, label_line, notes="#NOTES=Reduced with Exoplanet World. Original filter: Astrodon ExoPlanet-BB.", newline="\n"):
    return newline.join(["#TYPE=EXOPLANET", "#OBSCODE=RVBA", notes, filter_line, label_line,
                         "#DATE,DIFF,ERR", "2461326.31550077,0.9786628,0.0038044", ""])


class AavsoFilterTests(unittest.TestCase):
    def test_no_offered_filter_autofills_a_label_exosite_rejects(self):
        from exotic.api.filters import fwhm
        for name, bounds in standard_passbands().items():
            with self.subTest(name=name):
                for supplied in ((None, None), tuple(bounds)):
                    label, low, high = exotic_filter(name, *supplied)
                    if label == "Custom":
                        self.assertEqual([low, high], bounds, "The custom form keeps the exact passband")
                    else:
                        self.assertTrue(accepted(fwhm[label]["name"], label))

    def test_observed_rejections_use_the_custom_form_and_accepted_labels_stay_standard(self):
        self.assertEqual(exotic_filter("Astrodon ExoPlanet-BB"), ("Custom", 500.0, 1000.0))
        self.assertEqual(exotic_filter("PanSTARRS z-short", 826.0, 920.0), ("Custom", 826.0, 920.0))
        self.assertEqual(exotic_filter("Johnson V"), ("Johnson V", None, None))
        self.assertEqual(exotic_filter("Sloan r", 553.1, 693.1), ("Sloan r", 553.1, 693.1))
        self.assertEqual(exotic_filter("Johnson V", 510, 580), ("Custom", 510, 580), "Measured bounds stay custom")

    def test_existing_reports_are_rewritten_only_in_their_filter_label(self):
        for newline in ("\n", "\r\n"):
            original = report("#FILTER=CBB", ASTRODON, newline=newline)
            rewritten = compatible_report(original)
            lines = rewritten.split(newline)
            self.assertEqual(lines[3], "#FILTER=N/A")
            label = json.loads(lines[4].split("=", 1)[1])
            self.assertEqual((label["name"], label["desc"]), ("N/A", "Custom"))
            self.assertEqual(label["fwhm"], json.loads(ASTRODON.split("=", 1)[1])["fwhm"])
            self.assertEqual([line for i, line in enumerate(lines) if i not in (3, 4)],
                             [line for i, line in enumerate(original.split(newline)) if i not in (3, 4)])
            self.assertEqual(compatible_report(rewritten), rewritten)
        accepted_v = report("#FILTER=V", '#FILTER-XC={"name": "V", "desc": "Johnson V", "fwhm": [{"value": "502.8", "units": "nm"}, {"value": "586.8", "units": "nm"}]}')
        self.assertEqual(compatible_report(accepted_v), accepted_v)

    def test_a_rewritten_report_keeps_its_original_filter_name(self):
        rewritten = compatible_report(report("#FILTER=ZS", ASTRODON.replace("CBB", "ZS").replace("Astrodon ExoPlanet-BB", "PanSTARRS z-short"),
                                             notes="#NOTES=Refit with EXOTIC."))
        self.assertIn("#NOTES=Refit with EXOTIC. Original filter: PanSTARRS z-short.", rewritten)

    def test_reports_without_a_passband_are_left_unchanged(self):
        for text in (report("#FILTER=CBB", "#FILTER-XC=not json"), "#TYPE=EXOPLANET\n#FILTER=CBB\n"):
            self.assertEqual(compatible_report(text), text)

    def test_the_submission_package_carries_the_accepted_label(self):
        from app.runner import _create_submission_package
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "job" / "output"
            output.mkdir(parents=True)
            (output / "AAVSO_Qatar-1 b_2026-10-12.txt").write_text(report("#FILTER=CBB", ASTRODON))
            (output / "FinalLightCurve_Qatar-1 b_2026-10-12.png").write_bytes(b"\x89PNG")
            _create_submission_package(output)
            with zipfile.ZipFile(output.parent / "submission.zip") as package:
                packaged = package.read("AAVSO_Qatar-1 b_2026-10-12.txt").decode()
            self.assertIn("#FILTER=CBB\n", (output / "AAVSO_Qatar-1 b_2026-10-12.txt").read_text(), "EXOTIC's output is unchanged")
        self.assertIn("#FILTER=N/A\n", packaged)
        self.assertIn('"desc": "Custom"', packaged)

    def test_worker_and_submission_share_identical_rules(self):
        services = Path(__file__).resolve().parents[2]
        self.assertEqual((services / "worker/app/aavso_filters.py").read_bytes(), (services / "submission/app/aavso_filters.py").read_bytes())


if __name__ == "__main__":
    unittest.main()
