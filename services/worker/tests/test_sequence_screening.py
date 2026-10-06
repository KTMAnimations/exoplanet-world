import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.sequence_screening import add_sequence_screening, measure_background, screen_sequence
from app.reference_context import review_revision


class SequenceScreeningTests(unittest.TestCase):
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
