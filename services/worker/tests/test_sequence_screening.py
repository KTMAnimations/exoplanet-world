import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.sequence_screening import VERSION, add_sequence_screening, measure_background, screen_sequence
from app.reference_context import review_revision


class SequenceScreeningTests(unittest.TestCase):
    def rows(self, backgrounds, *, noise=3., times=True):
        return {str(i): {"background_adu": value, "background_noise_adu": noise,
                        "sample_count": 65536, "exposure_seconds": 60., "group": "60s",
                        **({"jd": 2459000. + i / 1440} if times else {})}
                for i, value in enumerate(backgrounds)}

    def test_smooth_background_changes_and_twilight_are_not_bad_frames(self):
        for backgrounds in [
            100 + np.arange(55) * 8.,
            100 + 500 * np.exp(-np.arange(55) / 7.),
            400 + 100 * np.sin(np.arange(55) / 12.),
            [100.] * 35 + [400.] * 20,
        ]:
            result = screen_sequence(self.rows(backgrounds))
            self.assertTrue(all(row["sequence_warning"] is None for row in result.values()),
                            {name: row["sequence_warning"] for name, row in result.items() if row["sequence_warning"]})

    def test_pixel_noise_and_material_change_floor_suppress_precise_but_trivial_differences(self):
        for backgrounds, noise in [([100.] * 54 + [108.], 3.), ([1000.] * 54 + [1030.], 1.)]:
            result = screen_sequence(self.rows(backgrounds, noise=noise, times=False))
            self.assertTrue(all(row["sequence_warning"] is None for row in result.values()))

    def test_an_isolated_bright_or_dark_frame_is_flagged_against_the_local_trend(self):
        for difference in [200., -200.]:
            backgrounds = 300 + np.arange(55) * 3.
            backgrounds[27] += difference
            rows = self.rows(backgrounds)
            # Dictionary/filename order is deliberately different from time order.
            rows = dict(reversed(list(rows.items())))
            result = screen_sequence(rows)
            flagged = [name for name, row in result.items() if row["sequence_warning"]]
            self.assertEqual(flagged, ["27"])
            self.assertAlmostEqual(result["27"]["background_expected_adu"], 381., places=4)
            self.assertIn("nearby background trend", result["27"]["sequence_warning"])
            self.assertNotIn("robust deviations", result["27"]["sequence_warning"])
            self.assertEqual(rows["27"]["background_adu"], backgrounds[27])

    def test_timestamped_boundaries_and_duplicate_or_missing_times_are_not_extrapolated(self):
        rows = self.rows([100.] * 55)
        rows["0"]["background_adu"] = 1000.
        rows["54"]["background_adu"] = 1000.
        rows["27"]["jd"] = None
        result = screen_sequence(rows)
        for name in ["0", "54", "27"]:
            self.assertIsNone(result[name]["sequence_warning"])
            self.assertIsNone(result[name]["background_deviation"])
        for row in rows.values():
            row["jd"] = 2459000.
        self.assertTrue(all(row["sequence_warning"] is None for row in screen_sequence(rows).values()))

    def test_flags_background_outlier_but_never_mixes_exposures(self):
        rows = {str(i): {"background_adu": 100+i%3, "background_noise_adu": 3., "sample_count": 10000, "exposure_seconds": 60., "group": "60s"} for i in range(7)}
        rows["6"]["background_adu"] = 300
        rows["other"] = {**rows["6"], "exposure_seconds": 120., "group": "120s"}
        result = screen_sequence(rows)
        self.assertIn("Unusual sky", result["6"]["sequence_warning"])
        self.assertTrue(all(result[str(i)]["sequence_warning"] is None for i in range(6)))
        self.assertIsNone(result["other"]["sequence_warning"])
        self.assertEqual(result["other"]["background_group_count"], 1)
        self.assertEqual(rows["6"]["background_adu"], 300)

    def test_unknown_exposure_and_short_sequences_are_unclassified(self):
        rows = {str(i): {"background_adu": 1000.*i, "background_noise_adu": 1., "sample_count": 100, "exposure_seconds": 60., "group": "group"} for i in range(4)}
        rows["unknown"] = {**rows["0"], "exposure_seconds": None}
        self.assertTrue(all(row["background_deviation"] is None for row in screen_sequence(rows).values()))

    def test_cache_and_advisory_statistics_preserve_originals_and_reference_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dataset = root / "dataset"
            dataset.mkdir()
            file = dataset / "a.fits"
            fits.writeto(file, np.random.default_rng(42).normal(100, 3, (100, 100)), fits.Header({"EXPTIME": 60, "FILTER": "V"}))
            original = file.read_bytes()
            review = {"frames": [{"path": file.name, "error": None, "width": 100, "height": 100}]}
            revision = review_revision(review)
            enriched = add_sequence_screening(dataset, review, revision)
            self.assertAlmostEqual(enriched["frames"][0]["screening"]["background_adu"], 100, delta=.2)
            self.assertEqual(review_revision(enriched), revision)
            self.assertEqual(file.read_bytes(), original)
            self.assertNotIn("excluded_frames", enriched)
            with patch("app.sequence_screening.measure_background", side_effect=AssertionError("rescan")):
                self.assertEqual(add_sequence_screening(dataset, review, revision), enriched)

    def test_invalid_exposure_is_not_inferred(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "a.fits"
            fits.writeto(file, np.arange(10000).reshape(100,100), fits.Header({"EXPTIME": "unknown"}))
            self.assertIsNone(measure_background(file)["exposure_seconds"])

    def test_old_warning_cache_is_recomputed_without_changing_exclusions_or_review_revision(self):
        import json
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dataset = root / "dataset"
            dataset.mkdir()
            review = {"frames": [{"path": f"{i}.fits", "error": None, "jd": 2459000. + i/1440} for i in range(55)]}
            revision = review_revision(review)
            cached = {name: {**value, "sequence_warning": "Old false positive"}
                      for name, value in self.rows([100.] * 55).items()}
            (root / "sequence-screening.json").write_text(json.dumps({"version": VERSION - 1, "revision": revision,
                "frames": {f"{name}.fits": value for name, value in cached.items()}}))
            exclusions = root / "frame-exclusions.json"
            exclusions.write_text('{"excluded_frames": ["3.fits"]}')
            measured = list(self.rows(100 + 500 * np.exp(-np.arange(55) / 7.)).values())
            with patch("app.sequence_screening.measure_background", side_effect=measured) as scan:
                enriched = add_sequence_screening(dataset, review, revision)
                self.assertEqual(scan.call_count, 55)
            self.assertTrue(all(frame["screening"]["sequence_warning"] is None for frame in enriched["frames"]))
            self.assertEqual(review_revision(enriched), revision)
            self.assertEqual(exclusions.read_text(), '{"excluded_frames": ["3.fits"]}')
            with patch("app.sequence_screening.measure_background", side_effect=AssertionError("rescan")):
                self.assertEqual(add_sequence_screening(dataset, review, revision), enriched)
