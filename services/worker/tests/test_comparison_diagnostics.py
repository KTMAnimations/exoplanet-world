import unittest
import sys
import importlib.util
import tempfile
from types import SimpleNamespace
from threading import Event
from unittest.mock import patch
from pathlib import Path

import numpy as np
from astropy.io import fits

from app.comparison_diagnostics import DiagnosticsManager, aperture_measurement, diagnose, summarize, spread_frames, cache_key, SINGLE_COMPARISON_WARNING
from app.models import ComparisonDiagnosticsRequest


class ComparisonDiagnosticTests(unittest.TestCase):
    def test_outside_start_frame_is_distinct_from_an_unmeasurable_in_frame_star(self):
        request = ComparisonDiagnosticsRequest(reference_file="later.fits", revision="a" * 64,
                                               target=(30, 30), comparisons=[(50, 50), (50, 95)])
        frames = [{"path": name} for name in ["first.fits", "later.fits"]]
        align = SimpleNamespace(find_transform=lambda *_: (lambda pixels: pixels + [0, 10], None))
        with patch.dict(sys.modules, {"astroalign": align}), patch(
            "app.comparison_diagnostics.read_identification_image", return_value=(np.zeros((100, 100)), fits.Header())
        ), patch("app.comparison_diagnostics.measure_star", return_value={"fwhm": 3}), patch(
            "app.comparison_diagnostics.aperture_measurement", side_effect=ValueError("No detectable star")
        ) as measure:
            result = diagnose(Path("/unused"), request, frames, Event(), lambda *_: None)
        self.assertEqual(measure.call_count, 3)
        self.assertTrue(result["points"][0]["stars"][1]["outside_frame"])
        self.assertNotIn("outside_frame", result["points"][0]["stars"][0])
        self.assertEqual(result["screening"]["retained"], [[50, 50]])

    def test_fixed_aperture_flux_is_background_subtracted_and_detects_saturation(self):
        yy, xx = np.indices((100, 100))
        signal = 1000*np.exp(-((xx-50)**2+(yy-50)**2)/(2*1.5**2))
        a = aperture_measurement(100+signal, (50,50), 5, saturation=900)
        b = aperture_measurement(500+signal, (50,50), 5)
        self.assertAlmostEqual(a["flux"], b["flux"], places=6)
        self.assertTrue(a["saturated"])
        self.assertIsNone(b["saturated"])
        self.assertAlmostEqual(a["x"], 50)
        self.assertGreater(a["snr"], 25)

    def test_common_transparency_changes_cancel_in_relative_ratios(self):
        points = [{"stars": [{"flux": factor*1000, "fwhm": 3, "snr": 40, "saturated": False}, {"flux": factor*800, "fwhm": 3, "snr": 40, "saturated": False}]} for factor in (.7,.8,.9,1,1.1,1.2)]
        result = summarize(points, 2)
        self.assertAlmostEqual(result[0]["relative_scatter_percent"], 0)
        self.assertEqual(result[0]["relative_frames"], 6)
        points[0]["stars"][0]["saturated"] = True
        self.assertEqual(summarize(points, 2)[0]["relative_frames"], 5)
        self.assertIsNone(summarize(points, 2)[0]["relative_flux"][0])

    def test_single_comparison_or_missing_measurements_never_claim_stability(self):
        points = [{"stars": [{"error": "not detected"}]} for _ in range(6)]
        result = summarize(points, 1)[0]
        self.assertEqual(result["measured_frames"], 0)
        self.assertIsNone(result["relative_scatter_percent"])

    def test_target_is_not_measured_or_used_as_a_comparison_reference(self):
        from pathlib import Path
        request = ComparisonDiagnosticsRequest(reference_file="ref.fits", revision="a"*64, target=(20,20), comparisons=[(50,50),(70,70)])
        frames = [{"path": "ref.fits", "observed_at": "2021-01-01"}]
        sample = {"flux": 100, "fwhm": 3, "snr": 30, "saturated": False}
        with patch.dict(sys.modules, {"astroalign": SimpleNamespace()}), patch("app.comparison_diagnostics.read_identification_image", return_value=(np.zeros((100,100)), fits.Header())), patch("app.comparison_diagnostics.measure_star", return_value={"fwhm": 3}), patch("app.comparison_diagnostics.aperture_measurement", return_value=sample) as measure:
            diagnose(Path("/unused"), request, frames, Event(), lambda *_: None)
        self.assertEqual(measure.call_count, 2)
        self.assertEqual([tuple(call.args[1]) for call in measure.call_args_list], [(50,50),(70,70)])

    @unittest.skipUnless(importlib.util.find_spec("astroalign"), "Full EXOTIC dependencies are installed in CI")
    def test_real_field_tracking_measures_comparisons_on_translated_frames(self):
        from scipy.ndimage import shift
        yy, xx = np.indices((200,200))
        sky = np.random.default_rng(42).normal(100, 1, (200,200))
        stars = np.zeros_like(sky)
        for x,y in [(50,50),(120,120),(60,130),(130,60),(85,85),(150,150),(40,160),(160,40),(90,155),(155,90),(35,100),(100,35)]:
            stars += 1000*np.exp(-((xx-x)**2+(yy-y)**2)/(2*1.6**2))
        with tempfile.TemporaryDirectory() as temporary:
            dataset = Path(temporary)
            frames = []
            for index in range(6):
                name = f"{index}.fits"
                data = sky+shift(stars*(1+index*.05), (index*.2,index*.3), order=1)
                fits.writeto(dataset/name, data, fits.Header({"SATURATE": 64000}))
                frames.append({"path": name, "observed_at": f"2021-01-01T00:0{index}:00"})
            request = ComparisonDiagnosticsRequest(reference_file="0.fits", revision="a"*64, target=(85,85), comparisons=[(50,50),(120,120)])
            result = diagnose(dataset, request, frames, Event(), lambda *_: None)
        self.assertEqual(result["alignment_failures"], 0)
        self.assertTrue(all(star["measured_frames"] == 6 for star in result["stars"]))
        self.assertTrue(all(star["relative_scatter_percent"] < 1 for star in result["stars"]))


class SpreadFrameTests(unittest.TestCase):
    def test_a_spread_covers_the_night_evenly_with_both_ends(self):
        frames = [{"path": f"{index:04}.fits"} for index in range(1596)]
        chosen = spread_frames(frames)
        self.assertEqual(len(chosen), 100)
        self.assertEqual((chosen[0], chosen[-1]), (frames[0], frames[-1]))
        self.assertEqual(chosen, sorted(chosen, key=lambda frame: frame["path"]))
        gaps = {int(b["path"][:4]) - int(a["path"][:4]) for a, b in zip(chosen, chosen[1:])}
        self.assertLessEqual(max(gaps) - min(gaps), 1)
        self.assertEqual(spread_frames(frames[:60]), frames[:60])

    def test_a_spread_check_has_its_own_key_and_a_full_check_keeps_the_old_one(self):
        import json
        from app.reference_context import review_revision
        with tempfile.TemporaryDirectory() as temporary:
            dataset = Path(temporary) / "dataset"
            dataset.mkdir()
            frames = [{"path": f"{index:03}.fits", "width": 100, "height": 100, "error": None} for index in range(150)]
            for frame in frames:
                fits.writeto(dataset/frame["path"], np.ones((100, 100)))
            review = {"frames": frames}
            (dataset.parent/"observation-review.json").write_text(json.dumps(review))
            request = ComparisonDiagnosticsRequest(reference_file="000.fits", revision=review_revision(review), target=(30, 30), comparisons=[(50, 50)])
            manager = DiagnosticsManager()
            full_path, full_frames, full_identity = manager.context(dataset, request)
            self.assertEqual(len(full_frames), 150)
            self.assertNotIn("spread_frames", full_identity)
            legacy = {**request.model_dump(mode="json"), "excluded_frames": []}
            legacy.pop("spread_frames")
            self.assertEqual(full_path.name, f"plate-solve-diagnostics-{cache_key(legacy)}.json")
            spread_path, chosen, _ = manager.context(dataset, request.model_copy(update={"spread_frames": True}))
            self.assertEqual(len(chosen), 100)
            self.assertNotEqual(spread_path, full_path)


class DiagnosticsPersistenceTests(unittest.TestCase):
    def test_selection_identity_and_cancel_survive_late_completion(self):
        import json
        from app.reference_context import review_revision
        with tempfile.TemporaryDirectory() as temporary:
            dataset = Path(temporary) / "dataset"
            dataset.mkdir()
            frames = [{"path": name, "width": 100, "height": 100, "error": None} for name in ["a.fits", "b.fits", "c.fits"]]
            for frame in frames:
                fits.writeto(dataset/frame["path"], np.ones((100,100)))
            review = {"frames": frames}
            (dataset.parent/"observation-review.json").write_text(json.dumps(review))
            request = ComparisonDiagnosticsRequest(reference_file="a.fits", revision=review_revision(review), target=(30,30), comparisons=[(50,50)], excluded_frames=["b.fits", "c.fits"])
            manager = DiagnosticsManager()
            began, release = Event(), Event()
            def delayed(*args):
                began.set()
                if not release.wait(2):
                    raise AssertionError("Test release timed out")
                # Even a non-cooperative result may not overwrite cancellation.
                return {"stars": []}
            try:
                original = manager.context(dataset, request)[0]
                reordered = request.model_copy(update={"excluded_frames": ["c.fits", "b.fits"]})
                self.assertEqual(manager.context(dataset, reordered)[0], original)
                for changed in [request.model_copy(update={"comparisons": [(60,60)]}), request.model_copy(update={"excluded_frames": []})]:
                    self.assertNotEqual(manager.context(dataset, changed)[0], original)
                with patch("app.comparison_diagnostics.diagnose", side_effect=delayed):
                    manager.start(dataset, request)
                    self.assertTrue(began.wait(2))
                    manager.cancel_all(dataset)
                    self.assertEqual(manager.status(dataset, request)["state"], "cancelled")
                    release.set()
                    manager.pool.shutdown(wait=True)
                    self.assertEqual(manager.status(dataset, request)["state"], "cancelled")
                with self.assertRaisesRegex(ValueError, "retained reference"):
                    manager.context(dataset, request.model_copy(update={"excluded_frames": ["a.fits"]}))
            finally:
                release.set()
                manager.pool.shutdown(wait=True)


class DiagnosticReuseTests(unittest.TestCase):
    def setUp(self):
        import json
        from app.reference_context import review_revision
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.dataset = Path(self.directory.name) / "dataset"
        self.dataset.mkdir()
        frames = [{"path": f"{letter}.fits", "width": 100, "height": 100, "error": None} for letter in "abcdef"]
        for frame in frames:
            fits.writeto(self.dataset/frame["path"], np.ones((100, 100)))
        review = {"frames": frames}
        (self.dataset.parent/"observation-review.json").write_text(json.dumps(review))
        self.request = ComparisonDiagnosticsRequest(reference_file="a.fits", revision=review_revision(review), target=(30, 30),
                                                     comparisons=[(40, 40), (50, 50), (60, 60)])
        self.manager = DiagnosticsManager()
        self.addCleanup(self.manager.pool.shutdown, wait=True)
        self.path, _, self.identity = self.manager.context(self.dataset, self.request)
        self.points = [{"file": f"{chr(97+i)}.fits", "observed_at": None, "stars": [
            {"flux": 1000, "fwhm": 2, "snr": 50, "saturated": False},
            {"flux": 1000, "fwhm": 3, "snr": 60, "saturated": False},
            {"flux": flux, "fwhm": 4, "snr": 70, "saturated": False},
        ]} for i, flux in enumerate([100, 300, 500, 1000, 2000, 4000])]
        self.saved = {"state": "succeeded", "request": self.identity, "stars": summarize(self.points, 3), "points": self.points,
                      "aperture_radii": [3, 4, 5], "alignment_failures": 0, "warnings": [], "completed_frames": 6, "total_frames": 6}
        self.manager.write(self.path, self.saved)

    def test_removal_reuses_measurements_and_recalculates_scatter_without_a_frame_scan(self):
        reduced = self.request.model_copy(update={"comparisons": [(50, 50), (40, 40)]})
        self.assertGreater(self.saved["stars"][0]["relative_scatter_percent"], 0)
        with patch("app.comparison_diagnostics.diagnose") as scan:
            result = self.manager.start(self.dataset, reduced)
        scan.assert_not_called()
        self.assertEqual(self.manager.tasks, {})
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual([star["median_fwhm"] for star in result["stars"]], [3, 2])
        self.assertTrue(all(star["relative_scatter_percent"] == 0 for star in result["stars"]))
        self.assertTrue(all(star["relative_frames"] == 6 for star in result["stars"]))
        self.assertEqual(result["aperture_radii"], [4, 3])
        self.assertEqual(result["request"]["comparisons"], [[50, 50], [40, 40]])
        self.assertTrue(self.manager.context(self.dataset, reduced)[0].exists(), "The projected summary survives reload")

    def test_one_remaining_star_cannot_keep_the_old_ensemble_scatter(self):
        result = self.manager.status(self.dataset, self.request.model_copy(update={"comparisons": [(40, 40)]}))
        self.assertIsNone(result["stars"][0]["relative_scatter_percent"])
        self.assertEqual(result["stars"][0]["relative_frames"], 0)
        self.assertIn(SINGLE_COMPARISON_WARNING, result["warnings"])

    def test_excluding_other_frames_reuses_only_retained_points_and_recomputes_screening(self):
        self.points[2]["stars"] = [{"error": "Field tracking unavailable: ValueError"}] * 3
        self.points[3]["stars"][0]["saturated"] = True
        self.saved["alignment_failures"] = 1
        self.manager.write(self.path, self.saved)
        reduced = self.request.model_copy(update={"excluded_frames": ["c.fits", "d.fits"]})
        with patch("app.comparison_diagnostics.diagnose") as scan:
            result = self.manager.start(self.dataset, reduced)
            restored = self.manager.start(self.dataset, self.request.model_copy(update={"excluded_frames": ["d.fits"]}))
        scan.assert_not_called()
        points = [self.points[i] for i in (0, 1, 4, 5)]
        self.assertEqual(result["points"], points)
        self.assertEqual(result["stars"], summarize(points, 3))
        self.assertEqual(result["alignment_failures"], 0)
        self.assertEqual(restored["alignment_failures"], 1)
        self.assertEqual((result["completed_frames"], result["total_frames"]), (4, 4))
        self.assertIsNone(result["stars"][0]["relative_scatter_percent"])
        self.assertIn("inconclusive", result["screening"]["warnings"][0])
        self.assertEqual(len(list(self.dataset.parent.glob("plate-solve-diagnostics-*.json"))), 1)

    def test_reuse_needs_every_retained_frame_and_does_not_assume_the_first_is_the_reference(self):
        request = self.request.model_copy(update={"reference_file": "b.fits"})
        path, _, identity = self.manager.context(self.dataset, request)
        self.points[0]["stars"][0] = {"outside_frame": True, "error": "Outside the image"}
        self.manager.write(path, {**self.saved, "request": identity})
        result = self.manager.status(self.dataset, request.model_copy(update={"excluded_frames": ["a.fits"]}))
        self.assertEqual(result["points"][0]["file"], "b.fits")
        self.assertEqual(result["screening"]["removed"], [])
        self.manager.write(path, {**self.saved, "request": identity, "points": self.points[:-1]})
        self.assertEqual(self.manager.status(self.dataset, request.model_copy(update={"excluded_frames": ["a.fits"]}))["state"], "idle")

    def test_new_stars_and_changed_reference_inputs_require_fresh_measurements(self):
        for changes in [{"comparisons": [(70, 70)]}, {"reference_file": "b.fits"}]:
            with self.subTest(changes=changes):
                self.assertEqual(self.manager.status(self.dataset, self.request.model_copy(update=changes))["state"], "idle")

    def test_a_moved_target_reuses_the_comparison_star_measurements(self):
        moved = self.manager.status(self.dataset, self.request.model_copy(update={"target": (31, 31)}))
        self.assertEqual(moved["state"], "succeeded")
        self.assertEqual(moved["request"]["target"], [31, 31])
        self.assertEqual(moved["points"], self.saved["points"])

    def test_removed_star_issues_are_removed_without_hiding_remaining_issues(self):
        self.saved["points"][0]["stars"] = [{"error": "First star lost"}, {"error": "Second star lost"}, {"error": "Third star lost"}]
        self.manager.write(self.path, self.saved)
        result = self.manager.status(self.dataset, self.request.model_copy(update={"comparisons": [(50, 50)]}))
        self.assertEqual(result["points"][0]["stars"], [{"error": "Second star lost"}])
        self.assertEqual(result["stars"][0]["measured_frames"], 5)

    def test_removal_keeps_an_active_scan_and_its_progress(self):
        pending = {"state": "solving", "request": self.identity, "completed_frames": 4, "total_frames": 6, "message": "Checking frame 4 of 6…"}
        self.manager.write(self.path, pending)
        self.manager.tasks[self.path] = Event()
        reduced = self.request.model_copy(update={"comparisons": [(40, 40), (50, 50)]})
        with patch("app.comparison_diagnostics.diagnose") as scan:
            result = self.manager.start(self.dataset, reduced)
        scan.assert_not_called()
        self.assertEqual(result["state"], "solving")
        self.assertEqual(result["completed_frames"], 4)
        self.assertEqual(list(self.manager.tasks), [self.path])
        self.assertFalse(self.manager.context(self.dataset, reduced)[0].exists(), "Do not persist an orphaned pending task")
        self.manager.tasks.pop(self.path)
        self.manager.write(self.path, self.saved)
        self.assertEqual(self.manager.status(self.dataset, reduced)["state"], "succeeded")

    def test_interrupted_or_other_algorithm_results_are_not_reused(self):
        self.manager.write(self.path, {"state": "solving", "request": self.identity})
        reduced = self.request.model_copy(update={"comparisons": [(40, 40)]})
        self.assertEqual(self.manager.status(self.dataset, reduced)["state"], "idle")
        self.manager.write(self.path.with_name("plate-solve-diagnostics-old-version.json"), self.saved)
        self.path.unlink()
        self.assertEqual(self.manager.status(self.dataset, reduced)["state"], "idle")


class DiagnosticPerformanceParityTests(unittest.TestCase):
    def test_batched_ratios_match_scalar_finite_ensemble_with_missing_and_saturated_samples(self):
        rng = np.random.default_rng(82)
        for count in (1, 2, 3, 10):
            points = [{"stars": [({"error": "unmeasurable"} if rng.random() < .2 else
                {"flux": float(rng.uniform(1, 10000)), "fwhm": 3., "snr": 50., "saturated": bool(rng.random() < .1)})
                for _ in range(count)]} for _ in range(31)]
            normalized = np.full((len(points), count), np.nan)
            for index in range(count):
                flux = np.array([point["stars"][index].get("flux", np.nan)
                    if not point["stars"][index].get("saturated") else np.nan for point in points])
                valid = np.isfinite(flux) & (flux > 0)
                if valid.any(): normalized[valid, index] = flux[valid] / np.median(flux[valid])
            actual = summarize(points, count)
            for index in range(count):
                expected = np.full(len(points), np.nan)
                for frame in range(len(points)):
                    others = normalized[frame, [i for i in range(count) if i != index]]
                    others = others[np.isfinite(others)]
                    if others.size and np.isfinite(normalized[frame, index]):
                        expected[frame] = normalized[frame, index] / np.median(others)
                valid = np.isfinite(expected)
                if valid.any(): expected[valid] /= np.median(expected[valid])
                self.assertEqual(actual[index]["relative_flux"], [float(v) if np.isfinite(v) else None for v in expected])

    def test_reference_pixels_are_decoded_only_once(self):
        request = ComparisonDiagnosticsRequest(reference_file="ref.fits", revision="a"*64,
            target=(30,30), comparisons=[(50,50)])
        image = np.zeros((100,100))
        with patch("app.comparison_diagnostics.read_identification_image", return_value=(image, fits.Header())) as read:
            diagnose(Path("/unused"), request, [{"path": "ref.fits"}], Event(), lambda *_: None)
        self.assertEqual(read.call_count, 1)
