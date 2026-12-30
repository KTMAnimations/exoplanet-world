import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from services.browser_runner import browser_support, engine


class BrowserFitProgressTests(unittest.TestCase):
    def test_trial_batches_preserve_disk_log_and_each_displayed_byte(self):
        sent = []
        lines = [f"  rprs: {n / 1000:.6f} ✓\n" for n in range(2100)] + ["\n", "x" * 9000, "last\n"]
        with tempfile.TemporaryDirectory() as folder, patch.object(engine, "emit", lambda **values: sent.append(values)), \
                patch.object(engine, "monotonic", return_value=1):
            path = Path(folder) / "exotic.log"
            log = engine.Log(path)
            with log.file:
                log.trial_progress(True)
                for line in lines:
                    self.assertEqual(log.write(line), len(line))
                    log.flush()
                self.assertEqual(path.read_bytes(), "".join(lines).encode())
                log.trial_progress(False)
        chunks = [data["log"] for data in sent]
        self.assertLess(len(chunks), 20)
        self.assertLessEqual(max(map(len, chunks)), 8000)
        self.assertEqual("\n".join(chunks), "\n".join(line[-8000:] for line in lines if line.strip()))

    def test_trial_batches_yield_to_progress_warnings_and_timeout(self):
        sent = []
        with tempfile.TemporaryDirectory() as folder, patch.object(engine, "emit", lambda **values: sent.append(values)), \
                patch.object(engine, "monotonic", return_value=1) as clock:
            log = engine.Log(Path(folder) / "exotic.log")
            with log.file:
                log.trial_progress(True)
                log.write("first")
                log.write("second")
                self.assertEqual(sent, [{"log": "first"}])
                clock.return_value += 0.1
                log.write("third")
                self.assertEqual(sent[-2:], [{"log": "second"}, {"log": "third"}])
                log.write("fourth")
                log.write("Warning: skipped")
                self.assertEqual(sent[-2:], [{"log": "fourth"}, {"log": "Warning: skipped"}])
                log.write("fifth")
                log.write("EXOPLANET_WORLD_STAGE: 78\tTesting")
                self.assertEqual(sent[-3:], [{"log": "fifth"}, {"log": "EXOPLANET_WORLD_STAGE: 78\tTesting"},
                                            {"progress": 78, "message": "Testing"}])

    def test_candidate_observer_flushes_before_events_and_on_failure(self):
        sent = []
        original = lambda fn, observer: observer
        fitting = SimpleNamespace(reporting_candidates=original)
        modules = {"app": SimpleNamespace(exotic_fitting=fitting), "engine": engine}
        with tempfile.TemporaryDirectory() as folder, patch.dict(sys.modules, modules), \
                patch.object(engine, "emit", lambda **values: sent.append(values)), patch.object(engine, "monotonic", return_value=5):
            root = Path(folder)
            log = engine.Log(root / "exotic.log")
            with log.file, self.assertRaisesRegex(ValueError, "no fit"), browser_support.browser_progress(root, log.trial_progress):
                trial = fitting.reporting_candidates(None)
                trial(0, 30)
                log.write("first")
                log.write("second")
                log.write("third")
                trial(15, 30)
                log.write("before error")
                raise ValueError("no fit")
            self.assertFalse(log.trials)
            self.assertIs(fitting.reporting_candidates, original)
        self.assertEqual(sent, [
            {"progress": 75, "message": "Testing photometry · 0 of 30 combinations"},
            {"log": "first"}, {"log": "second\nthird"},
            {"progress": 79, "message": "Testing photometry · 15 of 30 combinations"},
            {"log": "before error"},
        ])

    def test_the_final_fit_reports_the_samplers_own_percentage(self):
        sent = []
        with tempfile.TemporaryDirectory() as folder, patch.object(engine, "emit", lambda **values: sent.append(values)):
            log = engine.Log(Path(folder) / "exotic.log")
            status = lambda percent: f"Z=-297.8({percent}%) | Like=-290.16..-290.16 | it/evals=4360/7886 eff=58.2421% N=400\n"
            log.write(status(41.2))  #trial fit while testing photometry
            log.write("Fitting a Light Curve Model to Your Data\n")
            for percent in (12.4, 12.9, 57.0, 96.16):
                log.write(status(percent))
            log.write(status(8.0))   #next pass starts low
            log.write("FINAL PLANETARY PARAMETERS\n")
            log.write(status(99.0))  #nothing after fit counts as fit progress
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
