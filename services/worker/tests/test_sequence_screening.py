import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.sequence_screening import FLAG_SIGMA, VERSION, add_sequence_screening, measure_background, screen_sequence
from app.reference_context import review_revision


class SequenceScreeningTests(unittest.TestCase):
    def rows(self, backgrounds, *, noise=3., times=True):
        return {str(i): {"background_adu": value, "background_noise_adu": noise,
                        "sample_count": 65536, "exposure_seconds": 60., "group": "60s",
                        **({"jd": 2459000. + i / 1440} if times else {})}
                for i, value in enumerate(backgrounds)}

    def test_conservative_rule_for_odd_even_and_quantized_sequences(self):
        for values in [[100.] * 8 + [150., 300.], [100., 101., 102., 103., 104., 105., 110.],
                       [100.] * 52 + [103., 103.01, 90.], [10., 20., 30., 40., 50., 100.]]:
            ordered = sorted(values)
            median = ordered[len(ordered)//2]
            distances = sorted(abs(value-median) for value in values)
            spread = max(1., 1.4826*distances[len(distances)//2])
            expected = [i for i,value in enumerate(values) if abs(value-median) > 8.*spread]
            result = screen_sequence(self.rows(values, noise=100.))
            self.assertEqual([int(name) for name,row in result.items() if row["sequence_warning"]], expected)
            self.assertTrue(all(row["background_flag_sigma"] == FLAG_SIGMA == 8. for row in result.values()))
            for i,value in enumerate(values):
                self.assertAlmostEqual(result[str(i)]["background_deviation"], (value-median)/spread)

    def test_boundaries_and_bright_noise_regimes_are_not_hidden_by_local_detrending(self):
        values = [500.] * 15 + [100.] * 39 + [1000.]
        rows = self.rows(values)
        rows["0"]["jd"] = None
        result = screen_sequence(rows)
        self.assertEqual([int(name) for name,row in result.items() if row["sequence_warning"]], [*range(15), 54])
        self.assertEqual(result["0"]["background_expected_adu"], 100.)
        self.assertIn("threshold 8", result["54"]["sequence_warning"])
        self.assertTrue(all(row["background_comparison"] == "group-median" for row in result.values()))

    def test_reported_six_and_a_half_deviation_change_is_not_flagged_but_stronger_outlier_is(self):
        values = [1000. + [-11., 0., 11.][i % 3] for i in range(71)] + [1106., 1180.]
        result = screen_sequence(self.rows(values))
        self.assertEqual(result["71"]["background_group_count"], 73)
        self.assertAlmostEqual(result["71"]["background_deviation"], 6.5, delta=.01)
        self.assertIsNone(result["71"]["sequence_warning"])
        self.assertEqual([name for name, row in result.items() if row["sequence_warning"]], ["72"])

    def test_threshold_is_strict_even_when_background_is_quantized(self):
        result = screen_sequence(self.rows([100.] * 20 + [108., 108.01, 92., 91.99]))
        self.assertIsNone(result["20"]["sequence_warning"])
        self.assertIsNone(result["22"]["sequence_warning"])
        self.assertIsNotNone(result["21"]["sequence_warning"])
        self.assertIsNotNone(result["23"]["sequence_warning"])

    def test_background_is_the_sampled_lower_quartile_with_independent_pixel_noise(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary)/"a.fits"
            data = np.arange(650*500, dtype=float).reshape(500,650)
            fits.writeto(file, data, fits.Header({"EXPTIME": 60.}))
            sample = sorted(data[::5, ::6].ravel())
            measured = measure_background(file)
            self.assertEqual(measured["background_adu"], sample[len(sample)//4])
            self.assertEqual(measured["sample_count"], len(sample))
            self.assertAlmostEqual(measured["background_noise_adu"], 1.4826*np.median(np.abs(np.array(sample)-np.median(sample))))
            self.assertNotEqual(measured["background_adu"], np.median(sample))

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
            self.assertAlmostEqual(enriched["frames"][0]["screening"]["background_adu"], 98, delta=.2)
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
            values = [1000. + [-11., 0., 11.][i % 3] for i in range(71)] + [1106., 1180.]
            review = {"frames": [{"path": f"{i}.fits", "error": None, "jd": 2459000. + i/1440} for i in range(73)]}
            revision = review_revision(review)
            cached = {name: {**value, "sequence_warning": "Unusual sky background; threshold 3" if name in ("71", "72") else None}
                      for name, value in self.rows(values).items()}
            (root / "sequence-screening.json").write_text(json.dumps({"version": VERSION - 1, "revision": revision,
                "frames": {f"{name}.fits": value for name, value in cached.items()}}))
            exclusions = root / "frame-exclusions.json"
            exclusions.write_text('{"excluded_frames": ["3.fits"]}')
            measured = list(self.rows(values).values())
            with patch("app.sequence_screening.measure_background", side_effect=measured) as scan:
                enriched = add_sequence_screening(dataset, review, revision)
                self.assertEqual(scan.call_count, 73)
            self.assertIsNone(enriched["frames"][71]["screening"]["sequence_warning"])
            self.assertIn("threshold 8", enriched["frames"][72]["screening"]["sequence_warning"])
            self.assertEqual(sum(bool(frame["screening"]["sequence_warning"]) for frame in enriched["frames"]), 1)
            self.assertEqual(review_revision(enriched), revision)
            self.assertEqual(exclusions.read_text(), '{"excluded_frames": ["3.fits"]}')
            with patch("app.sequence_screening.measure_background", side_effect=AssertionError("rescan")):
                self.assertEqual(add_sequence_screening(dataset, review, revision), enriched)
