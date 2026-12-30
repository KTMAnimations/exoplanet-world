import unittest

from app.comparison_screening import mark_masked_comparisons, screen_candidates


class ComparisonScreeningTests(unittest.TestCase):
    def test_mostly_masked_apertures_need_two_reliable_alternatives(self):
        stars = [{"pixel": [i, i]} for i in range(4)]
        good = {"flux": 100, "saturated": False}
        missing = {"error": "Nonfinite pixels in the aperture"}
        points = [{"stars": [missing, missing if i < 6 else good, good, good]} for i in range(10)]
        data = {"points": points}
        marked = mark_masked_comparisons(stars[1:], stars, data)
        self.assertEqual(marked, [{**stars[1], "masked_majority": True}, *stars[2:]])
        self.assertFalse(any("masked_majority" in star for star in stars))
        self.assertEqual(mark_masked_comparisons(stars[:3], stars, data), stars[:3])
        self.assertEqual(mark_masked_comparisons(stars, stars, {"points": points[:4]}), stars)
        for value in ({"error": "Field tracking unavailable: no stars"}, {"flux": 999, "saturated": True}):
            changed = [{"stars": [*point["stars"][:-1], value]} for point in points]
            self.assertEqual(mark_masked_comparisons(stars, stars, {"points": changed}), stars)
        points[5]["stars"][1] = good
        self.assertEqual(mark_masked_comparisons(stars[1:], stars, data), stars[1:])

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
        self.assertIn("Retained for EXOTIC", warnings[0])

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

    def test_quality_failures_remain_available_alongside_good_alternatives(self):
        stars = [{"label": "good", "pixel": [20, 30]}, {"label": "bad", "pixel": [40, 50]}]
        accepted, rejected, warnings = screen_candidates(stars, {"points": [{"stars": [
            {"flux": 100, "snr": 30}, {"error": "outside frame"}]} for _ in range(10)]})
        self.assertEqual([star["label"] for star in accepted], ["good", "bad"])
        self.assertEqual([star["label"] for star in rejected], [])
        self.assertIn("bad: Unmeasurable", warnings[0])

    def test_all_flagged_candidates_are_retained_with_individual_notes(self):
        stars = [{"label": "bright", "pixel": [20, 30], "snr": 500},
                 {"label": "best coverage", "pixel": [40, 50], "snr": 30},
                 {"label": "never measured", "pixel": [60, 70], "snr": 1000}]
        points = [{"stars": [{"flux": 100, "snr": 500} if i < 2 else {"error": "outside frame"},
                              {"flux": 100, "snr": 30} if i < 4 else {"flux": 100, "saturated": True},
                              {"error": "no star"}]} for i in range(10)]
        accepted, rejected, warnings = screen_candidates(stars, {"points": points})
        self.assertEqual([star["label"] for star in accepted], ["bright", "best coverage", "never measured"])
        self.assertEqual(rejected, [])
        self.assertEqual(len(warnings), 3)
        self.assertIn("Retained for EXOTIC", warnings[0])

    def test_inconclusive_tracking_retains_every_reference_candidate(self):
        stars = [{"label": str(i), "pixel": [20 + i * 10, 30]} for i in range(10)]
        accepted, rejected, warnings = screen_candidates(stars, {"points": [{"stars": [
            {"error": "Field tracking unavailable: ValueError"} for _ in stars]} for _ in range(10)]})
        self.assertEqual(accepted, stars)
        self.assertEqual(rejected, [])
        self.assertIn("inconclusive", warnings[0])


if __name__ == "__main__":
    unittest.main()
