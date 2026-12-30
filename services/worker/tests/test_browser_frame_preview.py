import base64
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import numpy as np
from astropy.io import fits

from services.browser_runner import engine


class BrowserFramePreviewTests(unittest.TestCase):
    @staticmethod
    def preparation_dataset(root, count=12):
        dataset = root / "dataset"
        (dataset / "science").mkdir(parents=True)
        (dataset / "darks").mkdir()
        header = fits.Header({"EXPTIME": 30., "FILTER": "V", "TELESCOP": "Fixture", "INSTRUME": "CCD", "IMAGETYP": "LIGHT"})
        rng = np.random.default_rng(42)
        frames = []
        for index in range(count):
            name = f"science/{index:03}.fits"
            fits.writeto(dataset / name, rng.normal(1000 + index, 5, (24, 24)), header)
            frames.append({"path": name, "name": name, "width": 24, "height": 24,
                           "observed_at": None, "error": None, "warning": None})
        for index in range(2):
            dark_header = header.copy()
            dark_header["IMAGETYP"] = "DARK"
            fits.writeto(dataset / "darks" / f"dark-{index}.fits", np.full((24, 24), 2. + index), dark_header)
        (root / "observation-review.json").write_text(json.dumps({"frames": frames}))

    def test_batched_browser_checks_keep_the_exact_full_preparation_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            full, batched = Path(temporary) / "full", Path(temporary) / "batched"
            self.preparation_dataset(full)
            self.preparation_dataset(batched)
            expected = engine.prepare_frames(full)
            with patch("services.browser_runner.engine.monotonic", return_value=0):
                first = engine.prepare_frames(batched, incremental=True)
                actual = engine.prepare_frames(batched, incremental=True)
            self.assertEqual(first["state"], "preparing")
            self.assertEqual(first["completed"], 8)
            self.assertEqual(actual["state"], "succeeded")
            self.assertEqual(actual["completed"], 12)
            self.assertEqual(actual["frames"], expected["frames"])
            self.assertTrue(all(frame["calibration"]["applied"] == ["dark"] for frame in actual["frames"].values()))

    def test_exclusion_edit_checks_calibrations_once_and_preserves_valid_saved_choices(self):
        from app.inspector import calibration_review
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.preparation_dataset(root, count=3)
            engine.prepare_frames(root)
            review = engine.observation_review(root)
            original = (root / "observation-review.json").read_bytes()
            names = [frame["path"] for frame in review["frames"]]
            change = {"command": "review", "jobId": "fixture", "revision": review["revision"],
                      "excluded_frames": [names[2], names[0], names[2]]}
            with patch.object(engine, "root_for", return_value=root):
                with patch("app.inspector.calibration_review", wraps=calibration_review) as checked:
                    result = engine.dispatch(change)
                self.assertEqual(checked.call_count, 1)
                self.assertEqual([frame["path"] for frame in checked.call_args.args[1]], names[1:2])
                self.assertEqual(result["excluded_frames"], [names[0], names[2]])
                self.assertEqual(result, engine.observation_review(root))
                self.assertEqual(result["frame_preparation"], review["frame_preparation"])
                self.assertTrue(result["calibrations"]["darks"])
                saved = (root / "frame-exclusions.json").read_bytes()
                for invalid in ({"revision": "stale"}, {"excluded_frames": ["unknown"]}, {"excluded_frames": names}):
                    with self.assertRaises(ValueError):
                        engine.dispatch({**change, **invalid})
                (root / "dataset" / names[2]).write_bytes(b"broken")
                with self.assertRaisesRegex(ValueError, "retained science frame"):
                    engine.dispatch({**change, "excluded_frames": []})
                self.assertEqual((root / "frame-exclusions.json").read_bytes(), saved)
                self.assertEqual((root / "observation-review.json").read_bytes(), original)

    def test_a_slow_frame_yields_before_preparing_more_frames(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.preparation_dataset(root)
            with patch("services.browser_runner.engine.monotonic", side_effect=[0., 1.]):
                actual = engine.prepare_frames(root, incremental=True)
            self.assertEqual(actual["completed"], 1)
            self.assertEqual(actual["state"], "preparing")

    def test_browser_rechecks_frames_flagged_by_the_previous_reader(self):
        from app.frame_preparation import VERSION
        from app.reference_context import review_revision
        from app.sequence_screening import VERSION as SCREENING_VERSION
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.preparation_dataset(root, count=2)
            review = json.loads((root / "observation-review.json").read_text())
            failed = {frame["path"]: {"calibration_error": "[Errno 43] No such device"}
                      for frame in review["frames"]}
            (root / "frame-preparation.json").write_text(json.dumps({
                "version": VERSION - 1, "screening_version": SCREENING_VERSION,
                "revision": review_revision(review), "state": "succeeded", "completed": 2,
                "total": 2, "frames": failed}))
            reopened = engine.observation_review(root)
            self.assertEqual(reopened["frame_preparation"]["state"], "queued")
            self.assertTrue(all("calibration_error" not in frame for frame in reopened["frames"]))
            actual = engine.prepare_frames(root, incremental=True)
            self.assertEqual(actual["state"], "succeeded")
            self.assertEqual(actual["completed"], 2)
            self.assertTrue(all("calibration_error" not in frame for frame in actual["frames"].values()))

    def test_missing_calibration_shows_uploaded_pixels_without_enabling_explicit_calibration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dataset = root / "dataset"
            dataset.mkdir()
            pixels = np.arange(100, dtype=np.float64).reshape(10, 10) + 100
            header = fits.Header({"EXPTIME": 30., "FILTER": "V", "TELESCOP": "Fixture", "INSTRUME": "CCD"})
            fits.writeto(dataset / "science.fits", pixels, header)
            review = {"frames": [{"path": "science.fits", "name": "science.fits", "width": 10, "height": 10,
                                   "observed_at": None, "error": None, "warning": None}]}
            (root / "observation-review.json").write_text(json.dumps(review))

            preview = engine.frame(root, {"index": 0}, calibrated=True)
            self.assertEqual(preview["preview_view"], "uploaded")
            self.assertEqual(preview["calibration"]["applied"], [])
            self.assertFalse(preview["calibration"].get("existing_calibration"))
            self.assertEqual(preview["file"], "science.fits")
            np.testing.assert_array_equal(
                np.frombuffer(base64.b64decode(preview["pixels"]["data"]), dtype="<f4" if preview["pixels"]["dtype"] == "float32-le" else "<f8").astype(np.float64).reshape(10, 10), pixels)
            with self.assertRaisesRegex(ValueError, "no compatible bias, dark or flat"):
                engine.frame(root, {"index": 0}, calibrated=True, strict_calibration=True)


if __name__ == "__main__":
    unittest.main()
