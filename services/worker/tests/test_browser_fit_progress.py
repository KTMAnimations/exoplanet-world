import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.browser_runner import engine


class BrowserFitProgressTests(unittest.TestCase):
    def test_the_final_fit_reports_the_samplers_own_percentage(self):
        sent = []
        with tempfile.TemporaryDirectory() as folder, patch.object(engine, "emit", lambda **values: sent.append(values)):
            log = engine.Log(Path(folder) / "exotic.log")
            status = lambda percent: f"Z=-297.8({percent}%) | Like=-290.16..-290.16 | it/evals=4360/7886 eff=58.2421% N=400\n"
            log.write(status(41.2))  # a trial fit while photometry combinations are still being tested
            log.write("Fitting a Light Curve Model to Your Data\n")
            for percent in (12.4, 12.9, 57.0, 96.16):
                log.write(status(percent))
            log.write(status(8.0))   # the next pass starts low
            log.write("FINAL PLANETARY PARAMETERS\n")
            log.write(status(99.0))  # nothing after the fit is reported as fit progress
            log.file.close()
        fit = [(item["progress"], item["message"]) for item in sent if "message" in item]
        self.assertEqual(fit, [
            (84, "EXOTIC posterior fit · current pass 0%"),
            (85, "EXOTIC posterior fit · current pass 12%"),
            (89, "EXOTIC posterior fit · current pass 57%"),
            (92, "EXOTIC posterior fit · current pass 96%"),
            (92, "EXOTIC posterior fit · current pass 8%"),
        ])


if __name__ == "__main__":
    unittest.main()
