"""Truth isolation and pre-search eligibility in the optional research harness."""

import copy
import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[3]


@unittest.skipUnless(
    importlib.util.find_spec("celerite2"),
    "Optional offline celerite2 research dependency",
)
class CovarianceBenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "scripts"))
        spec = importlib.util.spec_from_file_location(
            "covariance_benchmark_test",
            ROOT / "scripts/benchmark-discovery-covariance.py",
        )
        cls.benchmark = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.benchmark
        spec.loader.exec_module(cls.benchmark)

    def test_manifest_rejects_catalogue_masks_timing_and_other_extractions(self):
        b = self.benchmark
        good = {
            "search": dict(b.Q.SEARCH),
            "inputs": [{"product": {"provenance_name": "SPOC"}}],
        }
        b.validate_manifest(good)
        for extra in (
            {"mask_known": True},
            {"known_period": 2.0},
            {"period_max": 30.0},
        ):
            bad = copy.deepcopy(good)
            bad["search"].update(extra)
            with self.assertRaises(ValueError):
                b.validate_manifest(bad)
        bad = copy.deepcopy(good)
        bad["inputs"][0]["product"]["provenance_name"] = "QLP"
        with self.assertRaises(ValueError):
            b.validate_manifest(bad)

    def run_case(self, failure=False):
        b = self.benchmark
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "input.fits"
            path.write_bytes(b"Frozen fixture; decoder is mocked")
            star = dict(
                radius=1.0, mass=1.0, teff=5800.0, logg=4.4, known_planet_period=2.0
            )
            item = {
                "id": "1-1",
                "tic": "1",
                "state": "ready",
                "path": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "star": star,
                "references": [{"label": 1, "period_days": 2.0}],
                "product": {"provenance_name": "SPOC"},
            }
            t = np.arange(0.0, 12.0, 0.01)
            curve = dict(
                time=t,
                flux=np.ones(len(t)),
                raw=np.ones(len(t)),
                error=np.full(len(t), 0.001),
            )
            truth = dict(period_days=2.0, epoch_btjd=0.5, duration_hours=2.0)
            case = dict(
                id="1-1-injection-0",
                tic="1",
                input_id="1-1",
                partition="test",
                kind="injection",
                seed=832,
                injection_index=0,
            )
            b.G.clear()
            b.G.update(
                inputs={item["id"]: item}, search=dict(b.Q.SEARCH), output=Path(temp)
            )
            with (
                patch.object(b.science, "load_curve", return_value=curve),
                patch.object(b.Q, "inject", return_value=(curve, truth)),
                patch.object(b, "search", return_value={"candidates": []}) as search,
            ):
                if failure:
                    search.side_effect = ValueError("Forced research search failure")
                result = b.run_case(case)
                args = search.call_args.args
                self.assertEqual(len(args), 5)
                self.assertEqual(args[4], b.Q.SEARCH)
                self.assertEqual(set(args[3]), {"radius", "mass", "teff", "logg"})
                self.assertNotIn("known_planet_period", args[3])
                self.assertNotIn("references", args[4])
                self.assertEqual(result["truths"], [truth])
                self.assertTrue(result["coverage"][0]["common_search_scope"])
                return result

    def test_labels_are_joined_after_search(self):
        self.assertEqual(self.run_case()["state"], "complete")

    def test_search_failure_preserves_presearch_truth_and_coverage(self):
        result = self.run_case(failure=True)
        self.assertEqual(result["state"], "failed")
        self.assertIn("Forced research search failure", result["error"])


if __name__ == "__main__":
    unittest.main()
