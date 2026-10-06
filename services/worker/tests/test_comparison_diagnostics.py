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

from app.comparison_diagnostics import DiagnosticsManager, aperture_measurement, diagnose, summarize
from app.models import ComparisonDiagnosticsRequest


class ComparisonDiagnosticTests(unittest.TestCase):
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
