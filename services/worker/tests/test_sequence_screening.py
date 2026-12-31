import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.sequence_screening import FLAG_SIGMA, _exact_bright_mean, measure_background, screen_sequence, star_signal


class SequenceScreeningTests(unittest.TestCase):
    def rows(self, backgrounds, *, noise=3., times=True):
        return {str(i): {"background_adu": value, "background_noise_adu": noise,
                        "sample_count": 65536, "exposure_seconds": 60., "group": "60s",
                        **({"jd": 2459000. + i / 1440} if times else {})}
                for i, value in enumerate(backgrounds)}

    def test_frames_whose_stars_fade_are_flagged_and_a_gradual_decline_is_not(self):
        rows = self.rows([100.] * 12)
        for i, signal in enumerate([1800., 1750., 1900., 1700., 1100., 900., 400., 60., 20., 30., 880., 1600.]):
            rows[str(i)]["star_signal_adu"] = signal
        result = screen_sequence(rows)
        self.assertEqual([int(name) for name, row in result.items() if row["star_warning"]], [6, 7, 8, 9])
        self.assertIn("99% fainter", result["8"]["star_warning"])
        self.assertFalse(any(row["sequence_warning"] for row in result.values()))
        #earlier frames without star signal stay
        self.assertFalse(any(row["star_warning"] for row in screen_sequence(self.rows([100.] * 12)).values()))

    def test_star_signal_ignores_single_hot_pixels(self):
        image = np.full((200, 200), 100.)
        image[::7, ::7] = 60000.
        self.assertEqual(star_signal(image), 0.)
        image[50:54, 50:54] = 4000.
        self.assertGreater(star_signal(image), 100.)

    def test_adjacent_pixel_minima_match_original_block_reduction(self):
        for dtype in (np.uint16, np.float32, np.float64):
            image = np.random.default_rng(88).normal(100, 15, (513, 515)).astype(dtype)
            if np.issubdtype(dtype, np.floating):
                image[::34, ::17] = np.nan
                image[::56, ::29] = np.inf
            image = image[:, ::-1]
            original = image.copy()
            low = image[:512, :514].reshape(256, 2, 257, 2).min(axis=(1, 3)).ravel().astype(float)
            low = low[np.isfinite(low)]
            count = max(50, len(low) // 5000)
            expected = np.partition(low, len(low) - count)[-count:].mean() - np.median(low)
            self.assertEqual(star_signal(image), expected)
            np.testing.assert_array_equal(image, original)

    def test_large_frame_bright_mean_matches_full_rank_and_order(self):
        rng = np.random.default_rng(462)
        for data in (rng.integers(1, 65535, (1023, 1024)), rng.normal(300., 45., (1024, 1024)).astype("f4")):
            data = data.astype(float)
            data[::41, ::37] = np.nan
            data[::67, ::91] = np.inf
            original = data.copy()
            low = data[:len(data)//2*2].reshape(len(data)//2, 2, 512, 2).min(axis=(1, 3))
            low = low[np.isfinite(low)]
            count = max(50, len(low)//5000)
            expected = np.partition(low, len(low)-count)[-count:].mean()
            self.assertEqual(_exact_bright_mean(low, count).tobytes(), expected.tobytes())
            self.assertEqual(star_signal(data).hex(), float(expected - np.median(low)).hex())
            np.testing.assert_array_equal(data, original)

    def test_uncertain_rank_precision_or_allocation_keeps_original_order(self):
        values = np.arange(1., 262145.)
        count = len(values)//5000
        sparse = np.zeros_like(values)
        sparse[:32*16:16] = 100.
        imprecise = values.copy()
        imprecise[1] = np.nextafter(values[-1], np.inf)
        self.assertIsNone(_exact_bright_mean(imprecise, count))
        self.assertIsNone(_exact_bright_mean(sparse, count))
        self.assertIsNone(_exact_bright_mean(np.ones_like(values), count))
        self.assertIsNone(_exact_bright_mean(-values, count))
        with patch("app.sequence_screening.np.partition", side_effect=MemoryError):
            self.assertIsNone(_exact_bright_mean(values, count))
        image = np.repeat(np.repeat(imprecise.reshape(512, 512), 2, axis=1), 2, axis=0)
        expected = np.partition(imprecise, len(values)-count)[-count:].mean() - np.median(imprecise)
        self.assertEqual(star_signal(image).hex(), float(expected).hex())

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

    def test_invalid_exposure_is_not_inferred(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "a.fits"
            fits.writeto(file, np.arange(10000).reshape(100,100), fits.Header({"EXPTIME": "unknown"}))
            self.assertIsNone(measure_background(file)["exposure_seconds"])
