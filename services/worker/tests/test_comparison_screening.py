import unittest

from app.comparison_screening import screen_candidates


class ComparisonScreeningTests(unittest.TestCase):
    def test_candidate_missing_only_at_start_is_removed_before_coverage_ranking(self):
        stars = [{"label": "visible", "pixel": [20, 30]}, {"label": "off frame", "pixel": [40, 50]}]
        points = [{"stars": [{"flux": 100, "snr": 20},
                             {"error": "Outside the image", "outside_frame": True}]}]
        points += [{"stars": [{"flux": 100, "snr": 20}, {"flux": 1000, "snr": 100}]} for _ in range(9)]
        retained, removed, _ = screen_candidates(stars, {"points": points})
        self.assertEqual([star["label"] for star in retained], ["visible"])
        self.assertEqual(removed[0]["label"], "off frame")
        self.assertIn("earliest retained frame", removed[0]["reason"])

    def test_best_fallback_must_be_visible_on_start_frame(self):
        stars = [{"label": "visible", "pixel": [20, 30]}, {"label": "off frame", "pixel": [40, 50]}]
        points = [{"stars": [{"flux": 100, "snr": 20}, {"error": "Outside the image", "outside_frame": True}]}]
        points += [{"stars": [{"error": "no star"}, {"flux": 1000, "snr": 100}]} for _ in range(9)]
        retained, removed, warnings = screen_candidates(stars, {"points": points})
        self.assertEqual([star["label"] for star in retained], ["visible"])
        self.assertEqual([star["label"] for star in removed], ["off frame"])
        self.assertIn("fallback", warnings[0])

    def test_all_candidates_off_start_frame_keep_a_fallback_and_require_review(self):
        samples = [{"error": "Outside the image", "outside_frame": True}] + [{"flux": 100}] * 9
        retained, removed, warnings = self.screen(samples)
        self.assertEqual(len(retained), 1)
        self.assertEqual(removed, [])
        self.assertTrue(any("before running" in warning for warning in warnings))

    def screen(self, samples, **extra):
        return screen_candidates([{"label": "candidate", "pixel": [20, 30]}],
            {"points": [{"stars": [sample]} for sample in samples], **extra})

    def test_lone_failed_candidate_is_retained_with_warning(self):
        accepted, rejected, warnings = self.screen([{"error": "outside frame"}] * 6 + [{"flux": 100}] * 4)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(rejected, [])
        self.assertIn("6/10", warnings[0])

    def test_lone_saturated_candidate_is_retained_with_warning(self):
        accepted, rejected, warnings = self.screen([{"flux": 100, "saturated": True}] * 6 + [{"flux": 100}] * 4)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(rejected, [])
        self.assertIn("Saturated", warnings[0])

    def test_noise_unknown_saturation_and_occasional_failure_are_retained(self):
        accepted, rejected, warnings = self.screen([{"flux": value, "saturated": None} for value in [1, 1000, 2, 900, 4, 800, 8, 700]]
            + [{"error": "outside frame"}, {"flux": 100, "saturated": True}], stars=[{"relative_scatter_percent": 90}])
        self.assertEqual(len(accepted), 1)
        self.assertEqual(rejected, [])

    def test_alignment_failure_is_not_evidence_of_bad_stars(self):
        accepted, rejected, warnings = self.screen([{"error": "Field tracking unavailable: ValueError"}] * 10)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(rejected, [])
        self.assertIn("inconclusive", warnings[0])

    def test_too_few_frames_is_inconclusive(self):
        accepted, rejected, warnings = self.screen([{"error": "outside frame"}] * 4)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(rejected, [])
        self.assertIn("inconclusive", warnings[0])

    def test_clear_failures_are_culled_when_a_good_alternative_exists(self):
        stars = [{"label": "good", "pixel": [20, 30]}, {"label": "bad", "pixel": [40, 50]}]
        accepted, rejected, warnings = screen_candidates(stars, {"points": [{"stars": [
            {"flux": 100, "snr": 30}, {"error": "outside frame"}]} for _ in range(10)]})
        self.assertEqual([star["label"] for star in accepted], ["good"])
        self.assertEqual([star["label"] for star in rejected], ["bad"])
        self.assertEqual(warnings, [])

    def test_all_bad_keeps_best_coverage_before_snr_and_reports_why(self):
        stars = [{"label": "bright", "pixel": [20, 30], "snr": 500},
                 {"label": "best coverage", "pixel": [40, 50], "snr": 30},
                 {"label": "never measured", "pixel": [60, 70], "snr": 1000}]
        points = [{"stars": [{"flux": 100, "snr": 500} if i < 2 else {"error": "outside frame"},
                              {"flux": 100, "snr": 30} if i < 4 else {"flux": 100, "saturated": True},
                              {"error": "no star"}]} for i in range(10)]
        accepted, rejected, warnings = screen_candidates(stars, {"points": points})
        self.assertEqual([star["label"] for star in accepted], ["best coverage"])
        self.assertEqual(len(rejected), 2)
        self.assertIn("fallback", warnings[0])

    def test_inconclusive_tracking_retains_every_reference_candidate(self):
        stars = [{"label": str(i), "pixel": [20 + i * 10, 30]} for i in range(10)]
        accepted, rejected, warnings = screen_candidates(stars, {"points": [{"stars": [
            {"error": "Field tracking unavailable: ValueError"} for _ in stars]} for _ in range(10)]})
        self.assertEqual(accepted, stars)
        self.assertEqual(rejected, [])
        self.assertIn("inconclusive", warnings[0])


if __name__ == "__main__":
    unittest.main()
