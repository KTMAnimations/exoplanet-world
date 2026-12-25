import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app import registration_preview as module
from app.registration_preview import APERTURE, ANNULUS, FILENAME, SOURCE, preview, registration_preview


def sums(count, target, comparison=None):
    data = {"target": np.zeros((count, 20, 19))}
    data["target"][:, APERTURE, ANNULUS] = target
    if comparison is not None:
        data["comp1"] = np.zeros((count, 20, 19))
        data["comp1"][:, APERTURE, ANNULUS] = comparison
    return data


class RegistrationPreviewTests(unittest.TestCase):
    def test_relative_flux_uses_only_finished_frames_and_valid_sums(self):
        times = 2460000.5 + np.arange(40) / 100
        target = np.full(40, 1000.); target[10:20] = 970.; target[5] = 0; target[6] = np.nan
        result = preview(sums(40, target, np.full(40, 2000.)), times, 30, 40)
        self.assertEqual((result["source"], result["frames"], result["total"], result["model"]), (SOURCE, 30, 40, []))
        self.assertEqual(len(result["points"]), 28)
        hours, flux, error = np.array(result["points"]).T
        self.assertTrue(np.all(np.diff(hours) > 0)); self.assertTrue(np.all(error == 0))
        self.assertAlmostEqual(np.median(flux), .5); self.assertAlmostEqual(flux.min(), .485)
        json.dumps(result, allow_nan=False)
        self.assertIsNone(preview(sums(40, target, np.zeros(40)), times, 30, 40), "No usable comparison sums yet")

    def test_the_steadiest_comparison_star_is_used(self):
        times = 2460000 + np.arange(40) / 1440
        target = np.full(40, 1000.)
        data = sums(40, target, np.where(np.arange(40) % 7 == 0, 1800., 2000.))  #comp1 jumps by 10 percent
        data["comp2"] = np.zeros((40, 20, 19))
        data["comp2"][:, APERTURE, ANNULUS] = 3000
        result = preview(data, times, 30, 40)
        self.assertEqual(result["comparison"], 2)
        self.assertLess(np.ptp([point[1] for point in result["points"]]), 1e-9)
        self.assertEqual(len(preview(sums(40, np.full(40, 5.)), times, 12, 40)["points"]), 12, "A lone target still shows its counts")

    def test_hook_writes_during_the_loop_never_changes_air_mass_and_removes_its_file(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_ROOT": folder}), \
                patch.object(module, "EVERY_SECONDS", 0):
            calls = []
            namespace = {"air_mass": lambda *args: calls.append(args) or 1.25}
            seen = []

            def entry():
                inputfiles = [f"{n}.fits" for n in range(45)]
                jd_times = 2460000.5 + np.arange(45) / 100
                aper_data = sums(45, np.zeros(45), np.zeros(45))
                for i, _name in enumerate(inputfiles):
                    seen.append(namespace["air_mass"]("header", i))
                    aper_data["target"][i, APERTURE, ANNULUS] = 1000 + i
                    aper_data["comp1"][i, APERTURE, ANNULUS] = 2000
                    if i == 41:
                        saved = json.loads((Path(folder) / FILENAME).read_text())
                        self.assertEqual((saved["frames"], saved["total"], len(saved["points"])), (40, 45, 40))

            with registration_preview(namespace, entry):
                entry()
                self.assertTrue((Path(folder) / FILENAME).is_file())
            self.assertEqual(seen, [1.25] * 45); self.assertEqual(len(calls), 45)
            self.assertFalse((Path(folder) / FILENAME).exists(), "Nothing is kept after the run")
            self.assertEqual(os.listdir(folder), [])

    def test_a_broken_display_never_stops_the_reduction(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_ROOT": folder}), \
                patch.object(module, "EVERY_SECONDS", 0), patch.object(module, "preview", side_effect=RuntimeError("bad")):
            namespace = {"air_mass": lambda *args: 1.5}

            def entry():
                inputfiles, jd_times, aper_data = ["a"] * 30, np.arange(30.), sums(30, np.ones(30))
                values = []
                for i, _name in enumerate(inputfiles):
                    values.append(namespace["air_mass"](i))
                return values

            with self.assertLogs("app.registration_preview", level="WARNING"), registration_preview(namespace, entry):
                self.assertEqual(entry(), [1.5] * 30)


if __name__ == "__main__":
    unittest.main()
