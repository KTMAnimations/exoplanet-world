"""frame at a time inputs stay bounded"""
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import numpy as np
from astropy.io import fits

from app.calibration import CalibrationSession, calibration_header, read_image
from app.exposure_timing import exposure_midpoint, midpoint_header
from app.frame_preparation import FramePreparation
from app.inspector import prepare_observation
from app.lco_inputs import native_lco_inputs
from app.models import ReductionSelection
from app.preview import calibrated_selection_preview
from app.reference_context import reference_context, review_revision
from app.storage import tree_size
from test_lco import raw_frame, image_data
from app.lco import frame_record, query


class LazyLcoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.dataset = self.root / "dataset"
        header = fits.getheader(io.BytesIO(image_data(frame_record(raw_frame(), query("HAT-P-32")))), ext=("SCI", 1))
        header.update(CTYPE1="RA---TAN", CTYPE2="DEC--TAN", CRPIX1=32., CRPIX2=32.,
                      CRVAL1=31., CRVAL2=46., CDELT1=-.0003, CDELT2=.0003)
        y, x = np.mgrid[:64, :64]
        signal = (100 + 5000 * np.exp(-((x-25.2)**2 + (y-30.1)**2)/8)
                  + 3000 * np.exp(-((x-45.1)**2 + (y-42.3)**2)/9)).astype(np.float32)
        mask = np.zeros(signal.shape, dtype=np.uint8)
        mask[2, 3], mask[4, 5] = 1, 8
        buffer = io.BytesIO()
        fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(signal, header, name="SCI"),
                      fits.CompImageHDU(mask, name="BPM")]).writeto(buffer)
        self.original = buffer.getvalue()
        archive = self.root / "input.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            for i in range(3):
                bundle.writestr(f"science/{i}.fits.fz", self.original)
        selection = ReductionSelection(reference_frame="science/0.fits.fz", target=(25, 30), comparisons=[(45, 42)],
            planet_name="HAT-P-32 b", pixel_binning="1x1", filter_name="V", latitude=30.68, longitude=-104.01, elevation=2030)
        self.metadata = prepare_observation(archive=archive, dataset=self.dataset, output=self.root / "output",
                                           observer_code="TEST", selection=selection)
        self.staged = self.root / "science-input" / "000000.fits"
        with fits.open(self.dataset / "science/0.fits.fz") as hdus:
            self.expected = hdus["SCI"].data.astype(np.float64)
            self.expected[hdus["BPM"].data != 0] = np.nan
            header = hdus["SCI"].header.copy()
        self.context = reference_context(self.dataset)
        _, self.report = CalibrationSession(self.dataset).prepare(self.context)
        baseline_header = midpoint_header(calibration_header(header, self.report), exposure_midpoint(header))
        self.baseline = self.root / "baseline.fits"
        fits.writeto(self.baseline, self.expected, baseline_header)

    def test_matching_readonly_masks_skip_inflation_and_keep_pixel_indices(self):
        from app import lco_pixels
        with patch.object(lco_pixels, "_previous_mask", None):
            first, second = (self.dataset / f"science/{i}.fits.fz" for i in (0, 1))
            with fits.open(first, memmap=False) as hdus:
                array, _, _, count = lco_pixels.banzai_pixels(hdus)
                self.assertTrue(hdus["BPM"]._data_loaded)
                self.assertEqual(count, 2)
                np.testing.assert_array_equal(array, self.expected)
            for skip in (True, False):
                with fits.open(second, memmap=False) as hdus:
                    array, _, _, count = lco_pixels.banzai_pixels(hdus, metadata_only=skip)
                    self.assertFalse(hdus["BPM"]._data_loaded)
                    self.assertEqual(count, 2)
                    if skip:
                        self.assertIsNone(array)
                    else:
                        np.testing.assert_array_equal(array, self.expected)

    def test_masks_with_same_shape_must_match_every_byte(self):
        from app import lco_pixels
        first = self.dataset / "science/0.fits.fz"
        with patch.object(lco_pixels, "_previous_mask", None):
            with fits.open(first) as hdus:
                lco_pixels.banzai_pixels(hdus)
                modified = self.root / "other.fits.fz"
                hdus["BPM"].data[2, 3] = 0
                hdus["BPM"].data[6, 7] = 1
                hdus.writeto(modified)
            with fits.open(modified) as hdus:
                array, _, _, count = lco_pixels.banzai_pixels(hdus)
                self.assertTrue(hdus["BPM"]._data_loaded)
                self.assertEqual(count, 2)
                self.assertTrue(np.isfinite(array[2, 3]))
                self.assertTrue(np.isnan(array[6, 7]))
                hdus["BPM"].data[8, 9] = 2
                array, _, _, count = lco_pixels.banzai_pixels(hdus)
                self.assertEqual(count, 3)
                self.assertTrue(np.isnan(array[8, 9]))

    def test_exact_pixels_headers_times_and_upstream_photometry_match_staged_fits(self):
        #run image helpers without startup network io
        import ast
        import importlib.util
        import logging
        import warnings
        from astropy.time import Time
        from astropy.wcs import WCS, FITSFixedWarning
        import dateutil.parser as dup
        from photutils.aperture import CircularAperture
        from scipy.optimize import least_squares
        from scipy.stats import mode
        from exotic.plate_status import PlateStatus
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        names = {"corruption_check", "search_wcs", "gaussian_psf", "mesh_box", "fit_centroid", "aperPhot", "skybg_phot",
                 "exp_offset", "ut_date", "julian_date", "get_exp_time", "img_time_jd"}
        tree = ast.parse(source.read_text())
        helpers = ast.Module(body=[node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names], type_ignores=[])
        namespace = dict(np=np, fits=fits, Time=Time, WCS=WCS, FITSFixedWarning=FITSFixedWarning, warnings=warnings,
                         dup=dup, CircularAperture=CircularAperture, least_squares=least_squares, mode=mode,
                         log=logging.getLogger(__name__), plateStatus=PlateStatus(lambda *args, **kwargs: None))
        exec(compile(helpers, str(source), "exec"), namespace)
        corruption_check, search_wcs, fit_centroid, img_time_jd, aperPhot = (namespace[name] for name in
            ("corruption_check", "search_wcs", "fit_centroid", "img_time_jd", "aperPhot"))
        from exotic.inputs import check_imaging_files
        before = (fits.open, fits.getdata, fits.getheader)
        with native_lco_inputs(self.root):
            paths = check_imaging_files(self.root / "science-input", "science")
            self.assertEqual(len(paths), 3)
            self.assertEqual(corruption_check(paths), paths)
            pixels, header = fits.getdata(filename=self.staged, header=True)
            np.testing.assert_array_equal(pixels, self.expected)
            self.assertEqual(pixels.dtype, np.float64)
            self.assertEqual(header, fits.getheader(self.baseline))
            self.assertEqual(img_time_jd(header), img_time_jd(fits.getheader(self.baseline)))
            self.assertEqual(header["TIMEPIXR"], .5)
            self.assertTrue(search_wcs(str(self.staged)).is_celestial)
            for position in ([25.2, 30.1], [45.1, 42.3]):
                center = fit_centroid(pixels, position, 0)
                np.testing.assert_array_equal(center, fit_centroid(fits.getdata(self.baseline), position, 0))
                np.testing.assert_array_equal(aperPhot(pixels, 0, center[0], center[1], 5, 8),
                                              aperPhot(fits.getdata(self.baseline), 0, center[0], center[1], 5, 8))
            with fits.open(name=self.staged, memmap=False, lazy_load_hdus=False) as hdus:
                np.testing.assert_array_equal(hdus[0].data, self.expected)
            with self.assertRaisesRegex(ValueError, "read-only"):
                fits.open(self.staged, mode="update")
        self.assertEqual((fits.open, fits.getdata, fits.getheader), before)
        with self.assertRaises(IndexError):
            fits.getdata(self.staged)
        self.assertEqual((self.dataset / "science/0.fits.fz").read_bytes(), self.original)

    def test_review_and_background_use_identical_masked_pixels_without_image_caches(self):
        preview = calibrated_selection_preview(self.dataset, self.context)
        import base64
        pixels = np.frombuffer(base64.b64decode(preview["pixels"]["data"]), dtype="<f8").reshape(64, 64)
        np.testing.assert_array_equal(pixels, self.expected)
        np.testing.assert_array_equal(read_image(self.dataset / "science/0.fits.fz", calibrated=True)[0], self.expected)
        np.testing.assert_array_equal(read_image(self.dataset / "science/0.fits.fz")[0], self.expected)
        with fits.open(self.dataset / "science/0.fits.fz") as original:
            self.assertTrue(np.isfinite(original["SCI"].data[2, 3]), "The original SCI array is never edited")
        manager = FramePreparation()
        try:
            review = json.loads((self.root / "observation-review.json").read_text())
            payload = manager.start(self.dataset, review, review_revision(review))
            task = manager.tasks.get(manager.path(self.dataset))
            if task: task.result(timeout=10)
            saved = manager.status(self.dataset, payload["revision"])
            self.assertEqual(saved["state"], "succeeded")
            self.assertTrue(all(info["view"] == "calibrated" and not info.get("calibration_error") for info in saved["frames"].values()))
            self.assertEqual(len(list((self.root / "preview-calibration" / "display").glob('*.json.gz'))), 3)
            with patch('app.preview.read_image', side_effect=AssertionError('Background preparation already made this overview')):
                compact = calibrated_selection_preview(self.dataset, self.context, prepared=saved['frames'][self.context['reference_file']]['calibration'], max_size=512)
            self.assertEqual(compact['resolution'], 'preview')
            self.assertEqual(manager.start(self.dataset, review, payload["revision"])["state"], "succeeded")
            #cache cleanup must not restart the night
            shutil.rmtree(self.root / "preview-calibration")
            self.assertEqual(manager.status(self.dataset, payload["revision"]), saved)
            with patch.object(manager, "run", side_effect=AssertionError("Unnecessary sequence recheck")):
                self.assertEqual(manager.start(self.dataset, review, payload["revision"]), saved)
            regenerated = calibrated_selection_preview(self.dataset, self.context,
                prepared=saved["frames"][self.context["reference_file"]]["calibration"])
            self.assertEqual(regenerated["pixels"], preview["pixels"])
            self.assertEqual(regenerated["calibration"], preview["calibration"])
        finally:
            manager.pool.shutdown(wait=True)
        self.assertFalse(list((self.root / "preview-calibration").rglob("*.fits")))
        self.assertLess(tree_size(self.root / "science-input"), 100000)
        self.assertLess(tree_size(self.root / "preview-calibration"), 100000)

    def test_header_reads_never_decode_science_and_failed_context_restores_astropy(self):
        before = fits.open
        with self.assertRaisesRegex(RuntimeError, "fixture"):
            with native_lco_inputs(self.root), patch("app.lco_inputs.banzai_pixels", side_effect=AssertionError("decoded")):
                self.assertEqual(fits.getheader(filename=self.staged, ext=0)["NAXIS1"], 64)
                raise RuntimeError("fixture")
        self.assertIs(fits.open, before)

    def test_serialized_headers_are_lazy_and_fresh_for_every_request(self):
        original = fits.getheader(self.baseline).tostring()
        with patch.object(fits.Header, "fromstring", side_effect=AssertionError("eager parse")):
            with native_lco_inputs(self.root):
                pass
        with native_lco_inputs(self.root):
            first = fits.getheader(self.staged)
            self.assertEqual(first.tostring(), original)
            first["EXPTIME"] = -1
            with fits.open(self.staged) as hdus:
                self.assertEqual(hdus[0].header.tostring(), original)
                hdus[0].header["EXPTIME"] = -2
            self.assertEqual(fits.getheader(self.staged).tostring(), original)

    def test_non_fits_or_partial_staged_headers_are_rejected(self):
        path = self.root / "science-input" / "lco-inputs.json"
        saved = json.loads(path.read_text())
        entry = saved["files"][self.staged.name]
        for invalid in (entry["header"][:-1], "x" * 2880, None):
            entry["header"] = invalid
            path.write_text(json.dumps(saved))
            with self.assertRaisesRegex(ValueError, "reduction header"), native_lco_inputs(self.root):
                pass

    def test_open_checks_integrity_without_decoding_until_data_is_requested(self):
        from app import lco_inputs
        with native_lco_inputs(self.root), patch.object(lco_inputs, "banzai_pixels", wraps=lco_inputs.banzai_pixels) as decode:
            for path in sorted((self.root / "science-input").glob("*.fits")):
                with fits.open(name=path, memmap=False, lazy_load_hdus=False) as hdus:
                    self.assertEqual(hdus[0].shape, self.expected.shape)
                    self.assertEqual(hdus[0].header, fits.getheader(self.baseline))
            self.assertEqual(decode.call_count, 0)
            with fits.open(self.staged) as hdus:
                pixels = hdus[0].data
                self.assertEqual(pixels.tobytes(), self.expected.tobytes())
                self.assertEqual(pixels.dtype, np.float64)
                self.assertIs(hdus[0].data, pixels)
                self.assertEqual(hdus[0].header, fits.getheader(self.baseline))
            self.assertEqual(decode.call_count, 1)
            #new hdu gets its own pixels
            pixels[:] = 0
            with fits.open(self.staged) as hdus:
                self.assertEqual(hdus[0].data.tobytes(), self.expected.tobytes())
            self.assertEqual(decode.call_count, 2)

    def test_lazy_data_rechecks_an_original_changed_after_open(self):
        source = self.dataset / "science/0.fits.fz"
        with native_lco_inputs(self.root), fits.open(self.staged) as hdus:
            raw = source.read_bytes()
            source.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "integrity check"):
                _ = hdus[0].data
            self.assertNotIn("data", hdus[0].__dict__)

    def test_changed_original_and_traversal_fail_instead_of_returning_raw_pixels(self):
        path = self.dataset / "science/0.fits.fz"
        raw = path.read_bytes()
        path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        with native_lco_inputs(self.root), self.assertRaisesRegex(ValueError, "integrity check"):
            fits.getdata(self.staged)
        manifest = self.root / "science-input/lco-inputs.json"
        payload = json.loads(manifest.read_text())
        payload["files"]["000000.fits"]["source"] = "../outside.fits"
        manifest.write_text(json.dumps(payload))
        with self.assertRaisesRegex(ValueError, "Invalid LCO reduction source"):
            with native_lco_inputs(self.root):
                self.fail("Must refuse an invalid mapping")

    def test_missing_or_changed_sources_after_first_read_are_fatal(self):
        source = self.dataset / "science/0.fits.fz"
        with native_lco_inputs(self.root):
            fits.getdata(self.staged)
            raw = source.read_bytes()
            source.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "integrity check"):
                fits.getdata(self.staged)
            source.unlink()
            with self.assertRaisesRegex(ValueError, "could not be read"):
                fits.open(self.staged)

    def test_child_script_import_mode_and_sequential_reading(self):
        #production runs script outside package path
        directory = Path(__file__).resolve().parents[1] / "app"
        script = '''import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from exotic_process import native_lco_inputs
from astropy.io import fits
root = Path(sys.argv[2])
with native_lco_inputs(root):
    for path in sorted((root / "science-input").glob("*.fits")):
        with fits.open(path) as hdus:
            assert hdus[0].data.shape == (64, 64)
            assert hdus[0].header["TIMEPIXR"] == .5
print("3 exact frames read")
'''
        result = subprocess.run([sys.executable, "-c", script, str(directory), str(self.root)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("3 exact frames read", result.stdout)
