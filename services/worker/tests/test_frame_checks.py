import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.frame_checks import FRAME_CHECKS_VERSION, add_cached_frame_warnings, frame_warning, image_statistics
from app.reference_context import review_revision


class FrameCheckTests(unittest.TestCase):
    @staticmethod
    def noisy_field():
        return np.random.default_rng(42).normal(450, 1.5, (100, 120))

    def test_many_single_pixel_peaks_warn_without_claiming_invalid_data_or_changing_pixels(self):
        data = self.noisy_field()
        for y in (15, 35, 55, 75):
            for x in (15, 35, 55, 75, 95):
                data[y, x] += 500
        original = data.copy()
        warning = image_statistics(data)["warning"]
        self.assertIn("Single-pixel detections dominate (20/20 bright peaks)", warning)
        self.assertIn("star field unverified", warning)
        self.assertIn("Possible hot pixels or undersampling", warning)
        np.testing.assert_array_equal(data, original)

    def test_resolved_stars_noise_or_one_spike_do_not_flag_the_whole_frame(self):
        noise = self.noisy_field()
        self.assertIsNone(image_statistics(noise)["warning"])
        noise[50, 50] += 5000
        self.assertIsNone(image_statistics(noise)["warning"])
        yy, xx = np.indices(noise.shape)
        for y in (15, 35, 55, 75):
            for x in (15, 35, 55, 75, 95):
                noise += 500 * np.exp(-((xx-x)**2+(yy-y)**2)/(2*1.2**2))
        self.assertIsNone(image_statistics(noise)["warning"])

    def test_bright_detector_spikes_do_not_hide_a_fainter_resolved_star_field(self):
        data = self.noisy_field()
        for y in (15, 35, 55, 75):
            for x in (15, 35, 55, 75, 95):
                data[y, x] += 1500
        yy, xx = np.indices(data.shape)
        # All twenty detector spikes outrank this real multi-pixel profile.
        data += 300 * np.exp(-((xx-105)**2+(yy-85)**2)/(2*1.2**2))
        original = data.copy()
        self.assertIsNone(image_statistics(data)["warning"])
        np.testing.assert_array_equal(data, original)

    def test_small_noisy_wings_around_spikes_do_not_count_as_a_resolved_source(self):
        data = self.noisy_field()
        for y in (15, 35, 55, 75):
            for x in (15, 35, 55, 75, 95):
                data[y, x] += 1500
                data[y, x-1] += 3
                data[y, x+1] += 3
        self.assertIn("Single-pixel", image_statistics(data)["warning"])

    def test_spikes_on_edges_and_nonfinite_neighbors_do_not_create_false_morphology_flags(self):
        data = self.noisy_field()
        data[:3, ::5] += 500
        self.assertIsNone(image_statistics(data)["warning"])
        for y in (15, 35, 55, 75):
            for x in (15, 35, 55, 75, 95):
                data[y, x] += 500
                data[y+2, x+2] = np.nan
        self.assertIsNone(image_statistics(data)["warning"])

    def test_mixed_field_requires_a_majority_and_quantized_background_is_supported(self):
        data = np.full((100, 120), 450, dtype=np.uint16)
        for y in (15, 35, 55, 75):
            for x in (15, 35, 55, 75, 95):
                data[y, x] += 500
        self.assertIn("Single-pixel", image_statistics(data)["warning"])
        # Give half the peaks real multi-pixel profiles: no majority of spikes.
        for y in (15, 35):
            for x in (15, 35, 55, 75, 95):
                data[y-1:y+2, x-1:x+2] += 50
        self.assertIsNone(image_statistics(data)["warning"])

    def test_one_bright_star_does_not_flag_the_whole_image(self):
        data = np.arange(600, dtype=float).reshape(20, 30)
        data[0, 0] = 65535
        statistics = image_statistics(data)
        self.assertIsNone(statistics["warning"])
        self.assertIsNone(statistics["overexposed_percent"])
        self.assertLess(statistics["maximum_percent"], 1)

    def test_flat_and_mostly_identical_pixels_have_measured_reasons(self):
        self.assertIn("same value", image_statistics(np.ones((10, 10)))["warning"])
        pixels = np.full(100, 3000.)
        pixels[:5] = 2500
        statistics = image_statistics(pixels)
        self.assertIn("95.0%", statistics["warning"])
        self.assertIn("maximum value", statistics["warning"])
        self.assertNotIn("saturat", statistics["warning"])
        self.assertIsNone(statistics["overexposed_percent"])
        pixels[5] = 2500
        self.assertIsNone(image_statistics(pixels)["warning"])

    def test_nonfinite_pixels_are_handled_without_changing_the_array(self):
        pixels = np.array([[np.nan, np.inf], [-np.inf, np.nan]])
        original = pixels.copy()
        self.assertEqual(image_statistics(pixels)["warning"], "No finite image pixels.")
        np.testing.assert_array_equal(pixels, original)
        self.assertIn("same value", image_statistics(np.array([np.nan, 12., 12.]))["warning"])

    def test_scanning_fits_is_read_only_and_does_not_make_exclusion_decisions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "flat-looking.fits"
            fits.writeto(file, np.ones((20, 30)))
            before = file.read_bytes()
            self.assertIn("same value", frame_warning(file))
            self.assertEqual(file.read_bytes(), before)
            self.assertEqual(list(root.iterdir()), [file])
            damaged = root / "broken.fits"
            damaged.write_bytes(b"not FITS")
            self.assertIn("could not read", frame_warning(damaged))
            self.assertEqual(damaged.read_bytes(), b"not FITS")

    def test_legacy_reviews_gain_cached_flags_without_changing_identity_or_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "dataset"
            dataset.mkdir()
            fits.writeto(dataset / "flat.fits", np.ones((10, 10)))
            fits.writeto(dataset / "stars.fits", np.arange(100).reshape(10, 10))
            review = {"frames": [{"path": name, "width": 10, "height": 10, "error": None}
                                for name in ["flat.fits", "stars.fits"]]}
            review_file = root / "observation-review.json"
            review_file.write_text(json.dumps(review))
            originals = {file: file.read_bytes() for file in [review_file, *dataset.iterdir()]}
            revision = review_revision(review)
            enriched = add_cached_frame_warnings(dataset, review, revision)
            self.assertIn("same value", enriched["frames"][0]["warning"])
            self.assertIsNone(enriched["frames"][1]["warning"])
            self.assertNotIn("excluded_frames", enriched)
            self.assertEqual(review_revision(enriched), revision)
            self.assertTrue(all("warning" not in frame for frame in review["frames"]))
            with patch("app.frame_checks.frame_warning") as scan:
                self.assertEqual(add_cached_frame_warnings(dataset, review, revision), enriched)
                scan.assert_not_called()
            for file, before in originals.items():
                self.assertEqual(file.read_bytes(), before)

    def test_changed_review_and_invalid_cache_are_rechecked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "dataset"
            dataset.mkdir()
            fits.writeto(dataset / "stars.fits", np.arange(100).reshape(10, 10))
            review = {"frames": [{"path": "stars.fits", "error": None}]}
            cache = root / "frame-checks.json"
            for content in ["invalid json", "[]", json.dumps({"version": 1, "revision": "old", "warnings": {}})]:
                cache.write_text(content)
                with patch("app.frame_checks.frame_warning", wraps=frame_warning) as scan:
                    add_cached_frame_warnings(dataset, review, "new")
                    scan.assert_called_once()

    def test_new_inspections_and_unreadable_frames_do_not_need_a_pixel_rescan(self):
        with tempfile.TemporaryDirectory() as directory:
            dataset = Path(directory) / "dataset"
            dataset.mkdir()
            reviewed = {"frame_checks_version": FRAME_CHECKS_VERSION,
                        "frames": [{"path": "stars.fits", "error": None, "warning": None}]}
            with patch("app.frame_checks.frame_warning") as scan:
                self.assertIs(add_cached_frame_warnings(dataset, reviewed, "revision"), reviewed)
                scan.assert_not_called()
            legacy = {"frames": [{"path": "broken.fits", "error": "Invalid timestamp"}]}
            with patch("app.frame_checks.frame_warning") as scan:
                enriched = add_cached_frame_warnings(dataset, legacy, "revision")
                self.assertEqual(enriched["frames"][0]["error"], "Invalid timestamp")
                scan.assert_not_called()

    def test_previous_checks_are_upgraded_even_when_every_frame_already_has_a_warning_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "dataset"
            dataset.mkdir()
            data = self.noisy_field()
            for y in (15, 35, 55, 75):
                for x in (15, 35, 55, 75, 95):
                    data[y, x] += 500
            file = dataset / "spikes.fits"
            fits.writeto(file, data)
            review = {"frames": [{"path": file.name, "width": 120, "height": 100,
                                 "error": None, "warning": None}]}
            revision = review_revision(review)
            cache = root / "frame-checks.json"
            cache.write_text(json.dumps({"version": 1, "revision": revision, "warnings": {file.name: None}}))
            before = file.read_bytes()
            enriched = add_cached_frame_warnings(dataset, review, revision)
            self.assertIn("Single-pixel", enriched["frames"][0]["warning"])
            self.assertEqual(enriched["frame_checks_version"], FRAME_CHECKS_VERSION)
            self.assertEqual(json.loads(cache.read_text())["version"], FRAME_CHECKS_VERSION)
            self.assertEqual(review_revision(enriched), revision)
            self.assertEqual(file.read_bytes(), before)
            self.assertIsNone(review["frames"][0]["warning"])
            self.assertNotIn("excluded_frames", enriched)
            with patch("app.frame_checks.frame_warning") as scan:
                cached = add_cached_frame_warnings(dataset, review, revision)
                self.assertEqual(cached, enriched)
                scan.assert_not_called()

    def test_cached_brightness_shortlist_false_positive_is_cleared_on_existing_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "dataset"
            dataset.mkdir()
            data = self.noisy_field()
            for y in (15, 35, 55, 75):
                for x in (15, 35, 55, 75, 95):
                    data[y, x] += 1500
            yy, xx = np.indices(data.shape)
            data += 300 * np.exp(-((xx-105)**2+(yy-85)**2)/(2*1.2**2))
            fits.writeto(dataset / "stars.fits", data)
            old_warning = "Single-pixel detections dominate (20/20 bright peaks)"
            review = {"frame_checks_version": 2, "frames": [{"path": "stars.fits", "error": None, "warning": old_warning}]}
            revision = review_revision(review)
            (root / "frame-checks.json").write_text(json.dumps({"version": 2, "revision": revision, "warnings": {"stars.fits": old_warning}}))
            updated = add_cached_frame_warnings(dataset, review, revision)
            self.assertIsNone(updated["frames"][0]["warning"])
            self.assertEqual(updated["frame_checks_version"], FRAME_CHECKS_VERSION)
            self.assertEqual(review_revision(updated), revision)

    def test_advisory_flags_do_not_invalidate_reference_but_geometry_changes_do(self):
        original = {"frames": [{"path": "science.fits", "width": 10, "height": 10, "error": None}]}
        flagged = {"frames": [{**original["frames"][0], "warning": "Check this image."}]}
        self.assertEqual(review_revision(original), review_revision(flagged))
        changed = {"frames": [{**flagged["frames"][0], "width": 12}]}
        self.assertNotEqual(review_revision(original), review_revision(changed))


if __name__ == "__main__":
    unittest.main()
