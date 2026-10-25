"""Frozen validation scores and live-path fallback for covariance review."""

import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from app.discovery.covariance import pipeline, review
from app.discovery import survey


FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "discovery_covariance_scores.json").read_text())


class CovarianceLiveTests(TestCase):
    def test_frozen_validation_scores_exactly_reproduced(self):
        for row in FIXTURES:
            self.assertAlmostEqual(
                review.predict(row["gp"], row["native"], row),
                row["expected_score"], places=12,
            )

    def test_qualified_survey_preserves_native_and_adds_separate_covariance_hypothesis(self):
        row = FIXTURES[0]
        native = {**row["native"], "analysis_lane": "baseline", "lane_rank": 1,
                  "depth_ppm": 4500., "transits": 19, "matches": []}
        result = {"tic": "198386011", "star": {},
                  "known": {"signals": [], "checks": [{"status": "checked"}]},
                  "candidates": [native]}
        times = np.arange(2769, 2796, 1 / 48)
        curve = {"time": times, "flux": np.ones(len(times)), "error": np.full(len(times), .001),
                 "sector": np.full(len(times), 54), "metadata": {"pipeline": "SPOC"}}
        request = {"survey": True, "shared": True, "period_min": .5,
                   "period_max": 15, "mask_known": False}
        with patch.object(pipeline, "search", return_value={
            "candidates": [row["gp"]], "noise_fit": row["noise_fit"],
            "precision_preparation": {}, "stages": {},
        }):
            pipeline.apply(result, [curve], request)
        self.assertEqual(result["covariance_review"]["state"], "complete")
        self.assertEqual(result["candidates"][0]["vetting"], native["vetting"])
        self.assertTrue(result["candidates"][0]["covariance_review"]["alert"])
        self.assertEqual(result["candidates"][1]["analysis_lane"], None)
        self.assertTrue(result["candidates"][1]["covariance_review"]["alert"])
        self.assertNotEqual(result["candidates"][0]["rank"], result["candidates"][1]["rank"])
        rows = survey.summarize({"results": [result]})
        promoted = next(row for row in rows if row["rank"] == result["candidates"][1]["rank"])
        self.assertEqual(promoted["flux_status"], "not_evaluated")
        self.assertTrue(promoted["followup_eligible"])
        self.assertEqual(survey.signal_group(promoted), "shortlist")

    def test_covariance_failure_keeps_original_review(self):
        native = FIXTURES[0]["native"]
        result = {"tic": "198386011", "candidates": [native]}
        times = np.arange(10, 11, 1 / 48)
        curve = {"time": times, "flux": np.ones(len(times)), "error": np.full(len(times), .001),
                 "sector": np.full(len(times), 54), "metadata": {"pipeline": "SPOC"}}
        request = {"survey": True, "shared": True, "period_min": .5,
                   "period_max": 15, "mask_known": False}
        with patch.object(pipeline, "search", side_effect=ValueError("qualification failed")):
            pipeline.apply(result, [curve], request)
        self.assertEqual(result["covariance_review"]["state"], "unavailable")
        self.assertEqual(result["candidates"], [native])
