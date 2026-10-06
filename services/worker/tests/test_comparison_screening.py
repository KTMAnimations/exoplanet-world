import unittest

from app.comparison_screening import screen_candidates


class ComparisonScreeningTests(unittest.TestCase):
    def screen(self, samples, **extra):
        return screen_candidates([{"label": "candidate", "pixel": [20, 30]}],
            {"points": [{"stars": [sample]} for sample in samples], **extra})

    def test_repeated_measurement_failure_is_rejected(self):
        accepted, rejected, _ = self.screen([{"error": "outside frame"}] * 6 + [{"flux": 100}] * 4)
        self.assertEqual(accepted, [])
        self.assertIn("6/10", rejected[0]["reason"])

    def test_repeated_known_saturation_is_rejected(self):
        accepted, rejected, _ = self.screen([{"flux": 100, "saturated": True}] * 6 + [{"flux": 100}] * 4)
        self.assertEqual(accepted, [])
        self.assertIn("Saturated", rejected[0]["reason"])

    def test_noise_unknown_saturation_and_occasional_failure_are_retained(self):
        accepted, rejected, _ = self.screen([{"flux": value, "saturated": None} for value in [1, 1000, 2, 900, 4, 800, 8, 700]]
            + [{"error": "outside frame"}, {"flux": 100, "saturated": True}], stars=[{"relative_scatter_percent": 90}])
        self.assertEqual(len(accepted), 1)
        self.assertEqual(rejected, [])

    def test_alignment_failure_is_not_evidence_of_bad_stars(self):
        accepted, rejected, warnings = self.screen([{"error": "Field tracking unavailable: ValueError"}] * 10)
        self.assertEqual(accepted, [])
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["pixel"], [20, 30])
        self.assertIn("inconclusive", rejected[0]["reason"])

    def test_too_few_frames_is_inconclusive(self):
        accepted, rejected, warnings = self.screen([{"error": "outside frame"}] * 4)
        self.assertEqual(accepted, [])
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["pixel"], [20, 30])
        self.assertIn("inconclusive", rejected[0]["reason"])


if __name__ == "__main__":
    unittest.main()
