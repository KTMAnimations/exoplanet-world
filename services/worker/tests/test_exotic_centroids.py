import ast
import builtins
import importlib.util
import io
import logging
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from photutils.aperture import CircularAperture
from scipy.optimize import least_squares
from scipy.stats import mode
from exotic.plate_status import PlateStatus

from app.exotic_centroids import NonFiniteReferenceStar, guarded_centroid
from app.exotic_fitting import guard_reference_comparisons
from app.exotic_process import EXOTIC_ERROR_PREFIX, captured_logging, main, noninteractive_input, run_exotic


def image_helpers():
    #runs pinned exotic without cli imports
    source = Path(importlib.util.find_spec("exotic.exotic").origin)
    names = {"mesh_box", "gaussian_psf", "fit_centroid", "aperPhot", "skybg_phot"}
    tree = ast.parse(source.read_text())
    body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    warnings = []
    status = PlateStatus(lambda message, **kwargs: warnings.append(message))
    namespace = dict(np=np, least_squares=least_squares, mode=mode, CircularAperture=CircularAperture,
                     log=logging.getLogger(__name__), plateStatus=status)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(source), "exec"), namespace)
    return namespace, status, warnings


class MaskedCentroidTests(unittest.TestCase):
    def setUp(self):
        self.helpers, self.status, self.warnings = image_helpers()
        self.status.initializeFilenames(["000000.fits", "000001.fits", "000002.fits"])
        self.status.setCurrentFilename("000001.fits")
        yy, xx = np.mgrid[:80, :90]
        self.image = 100. + 800. * np.exp(-((xx - 40.2)**2 + (yy - 35.4)**2) / 6.)
        self.original = self.helpers["fit_centroid"]
        self.fit = guarded_centroid(self.original, self.helpers["mesh_box"], self.status)

    def test_finite_windows_keep_upstream_centroids_and_photometry_exact(self):
        before = self.image.copy()
        expected = self.original(self.image, [40, 35], 0)
        actual = self.fit(self.image, [40, 35], 0)
        np.testing.assert_array_equal(actual, expected)
        aper = self.helpers["aperPhot"]
        np.testing.assert_array_equal(aper(self.image, 0, *actual[:2], 5, 8), aper(self.image, 0, *expected[:2], 5, 8))
        np.testing.assert_array_equal(self.image, before)
        self.assertEqual(self.warnings, [])

    def test_masked_window_reproduces_upstream_crash_then_continues_to_next_frame(self):
        broken = self.image.copy()
        #masked core gives biased target measurement
        broken[35, 40] = np.nan
        with self.assertRaisesRegex(ValueError, "tolerances"):
            self.original(broken, [40, 35], 0)
        before = broken.copy()
        centers, fluxes = [], []
        for name, pixels in zip(self.status.filenameList, [self.image, broken, self.image]):
            self.status.setCurrentFilename(name)
            center = self.fit(pixels, [40, 35], 0)
            centers.append(center)
            fluxes.append(self.helpers["aperPhot"](pixels, 0, *center[:2], 5, 8)[0])
        centers = np.asarray(centers)
        #native badmask drops the missing measurement
        badmask = np.isnan(centers[:, 0]) | (centers[:, 0] == 0) | (np.asarray(fluxes) == 0) | np.isnan(fluxes)
        np.testing.assert_array_equal(badmask, [False, True, False])
        self.assertTrue(self.status.statusByFilename["000001.fits"]["masked_target"])
        np.testing.assert_array_equal(broken, before)

    def test_comparison_failure_is_local_logged_once_and_does_not_erase_other_stars(self):
        self.image[35, 40] = np.inf
        first = self.fit(self.image, [40, 35], 2)
        again = self.fit(self.image, [40, 35], 2)
        self.assertTrue(np.isnan(first).all() and np.isnan(again).all())
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("masked_comp2", self.status.statusByFilename["000001.fits"])
        #invalid pixel outside window changes nothing
        np.testing.assert_array_equal(self.fit(self.image, [65, 55], 1), self.original(self.image, [65, 55], 1))

    def test_first_image_fails_clearly_instead_of_poisoning_aperture_initialization(self):
        self.status.setCurrentFilename("000000.fits")
        self.image[35, 40] = np.nan
        with self.assertRaisesRegex(NonFiniteReferenceStar, "Exclude the earliest frame"):
            self.fit(self.image, [40, 35], 0)
        self.assertTrue(np.isnan(self.fit(self.image, [40, 35], 1)).all())

    def test_first_frame_retries_wcs_then_keeps_other_image_measurements(self):
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        main = next(node for node in ast.parse(source.read_text()).body
                    if isinstance(node, ast.FunctionDef) and node.name == "main")
        guard_reference_comparisons(main)
        registration = next(node for node in ast.walk(main) if isinstance(node, ast.Try)
                            and "wcs_hdr = search_wcs(fileName)" in ast.unparse(node.body[0]))
        code = compile(ast.fix_missing_locations(ast.Module(body=[registration], type_ignores=[])),
                       str(source), "exec")
        self.status.setCurrentFilename("000000.fits")
        yy, xx = np.mgrid[:80, :90]
        self.image += 500 * np.exp(-((xx - 20)**2 + (yy - 20)**2) / 6)
        self.image[55, 65] = np.nan
        comps = [[20, 20], [65, 55]]
        psfs = {name: np.zeros((1, 7)) for name in ("target", "comp1", "comp2")}
        distances = {name: np.zeros(2) for name in ("comp1", "comp2")}
        #native alignment recovers first star
        wcs = SimpleNamespace(is_celestial=True, world_to_pixel_values=lambda *_: np.array([65, 55]))
        context = dict(np=np, i=0, fileName=self.status.filename, search_wcs=lambda _: wcs,
                       imageData=self.image, fit_centroid=self.fit, exotic_UIprevTPX=40, exotic_UIprevTPY=35,
                       SimilarityTransform=lambda **_: lambda coord: [coord], ra_dec_wcs=comps,
                       exotic_infoDict={"comp_stars": comps}, psf_data=psfs, tar_comp_dist=distances)
        exec(code, context)
        self.assertTrue(np.isfinite(psfs["target"]).all() and np.isfinite(psfs["comp1"]).all())
        self.assertTrue(np.isfinite(distances["comp1"]).all())
        self.assertTrue(np.isnan(psfs["comp2"]).all() and np.isnan(distances["comp2"]).all())
        self.image[20, 20] = np.nan
        with self.assertRaisesRegex(ValueError, "No comparison star could be measured"):
            exec(code, context)

    def test_guard_honors_upstream_custom_box_argument(self):
        self.image[25, 28] = np.nan
        #smaller window excludes invalid wing pixel
        psf = self.helpers["gaussian_psf"]
        np.testing.assert_array_equal(self.fit(self.image, [40, 35], 0, psf, 5), self.original(self.image, [40, 35], 0, psf, 5))

    def test_masked_wings_recover_the_gaussian_without_replacing_pixels(self):
        self.image[25, 28] = np.nan
        self.image[47, 48] = np.inf
        before = self.image.copy()
        parameters = self.fit(self.image, [40, 35], 0)
        np.testing.assert_allclose(parameters[:3], [40.2, 35.4, 800.], atol=1e-5)
        np.testing.assert_allclose(parameters[3:5], [np.sqrt(3), np.sqrt(3)], atol=1e-5)
        np.testing.assert_array_equal(self.image, before)
        self.assertEqual(self.fit.masked_fits, 1)
        self.assertEqual(self.warnings, [])

    def test_a_shifted_masked_core_is_rejected_even_if_the_requested_core_is_clear(self):
        yy, xx = np.mgrid[:80, :90]
        pixels = 100. + 800. * np.exp(-((xx - 45.2)**2 + (yy - 35.4)**2) / 6.)
        pixels[35, 45] = np.nan
        self.assertTrue(np.isnan(self.fit(pixels, [40, 35], 0)).all())

    def test_masked_wing_centers_remain_accurate_with_noise_and_asymmetric_missing_samples(self):
        rng = np.random.default_rng(42)
        for _ in range(5):
            pixels = self.image + rng.normal(0, 1., self.image.shape)
            pixels[22:29, 27:31] = np.nan
            parameters = self.fit(pixels, [40, 35], 0)
            np.testing.assert_allclose(parameters[:2], [40.2,35.4], atol=.01)
            self.assertAlmostEqual(parameters[2], 800., delta=5.)


class LauncherTests(unittest.TestCase):
    def test_header_wcs_disagreement_keeps_reviewed_target_without_a_cli_prompt(self):
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        functions = {"check_coordinates", "validate_pixel_coordinates", "prompt_user_for_coordinates"}
        body = [node for node in ast.parse(source.read_text()).body
                if isinstance(node, ast.FunctionDef) and node.name in functions]
        namespace, _, _ = image_helpers()
        namespace.update(log_info=Mock(), user_input=Mock(side_effect=AssertionError("Unexpected CLI prompt")), record=Mock())
        exec(compile(ast.Module(body=body, type_ignores=[]), str(source), "exec"), namespace)
        exec("def main():\n    record(check_coordinates(1216., 1210., 1205., 1185., 1., 1., 1205, 1185))\n", namespace)
        original_prompt = namespace["prompt_user_for_coordinates"]
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_ROOT": directory}), \
             patch("app.exotic_process.runpy.run_module", return_value=namespace):
            run_exotic()
            audit = json.loads((Path(directory) / "photometry-review.json").read_text())
        namespace["record"].assert_called_once_with((1216., 1210.))
        namespace["user_input"].assert_not_called()
        self.assertEqual(audit["wcs_target_disagreements"], [
            {"selected_pixel": [1216., 1210.], "header_wcs_pixel": [1205., 1185.]}
        ])
        self.assertIs(namespace["prompt_user_for_coordinates"], original_prompt)

    def test_unexpected_cli_input_fails_with_an_actionable_prompt(self):
        original = builtins.input
        with noninteractive_input():
            with self.assertRaisesRegex(ValueError, "EXOTIC needs additional observation metadata: Missing value"):
                input("Missing value")
        self.assertIs(builtins.input, original)

    def test_initial_comparison_preflight_keeps_good_stars_and_records_mask_policy(self):
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        main = next(node for node in ast.parse(source.read_text()).body
                    if isinstance(node, ast.FunctionDef) and node.name == "main")
        loop = next(node for node in ast.walk(main) if isinstance(node, ast.For)
                    and isinstance(node.target, ast.Name) and node.target.id == "ifile")
        statements = next(value for node in ast.walk(main) for _, value in ast.iter_fields(node)
                          if isinstance(value, list) and loop in value)
        index = statements.index(loop)
        entry = ast.parse("def main():\n    inputfiles = files.copy()\n    times = np.arange(len(files))\n    jd_times = times.copy()\n    exotic_infoDict = info\n").body[0]
        entry.body.extend(statements[index-1:index+3])
        namespace, status, _ = image_helpers()
        status.initializeFilenames(["000000.fits"])
        yy, xx = np.mgrid[:80, :90]
        pixels = (100. + 800. * np.exp(-((xx-40.2)**2+(yy-35.4)**2)/6.)
                  + 600. * np.exp(-((xx-20.1)**2+(yy-20.3)**2)/6.))
        pixels[25,28] = np.nan  #wing pixel with intact source cores
        pixels[55,65] = np.nan  #other comparison core is unusable
        before = pixels.copy()
        info = {"comp_stars": [[20,20],[65,55]], "notes": "Original observing notes."}
        namespace.update(files=np.asarray(status.filenameList), fits=SimpleNamespace(getdata=Mock(return_value=pixels)),
                         exotic_UIprevTPX=40, exotic_UIprevTPY=35, log_info=Mock(), info=info)
        exec(compile(ast.fix_missing_locations(ast.Module(body=[entry],type_ignores=[])),str(source),"exec"),namespace)
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{"EXOPLANET_WORLD_JOB_ROOT":directory}), \
             patch("app.exotic_process.runpy.run_module",return_value=namespace):
            run_exotic()
            audit = json.loads((Path(directory)/"photometry-review.json").read_text())
        self.assertEqual(info["comp_stars"],[[20,20]])
        self.assertIn("finite wing samples",info["notes"])
        self.assertEqual(audit["omitted_comparisons"],[{"label":"C2","pixel":[65,55]}])
        self.assertEqual(audit["unavailable_target_frames"],[])
        np.testing.assert_array_equal(pixels,before)

    def test_masked_reference_error_survives_the_pinned_initial_target_search(self):
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        main = next(node for node in ast.parse(source.read_text()).body
                    if isinstance(node, ast.FunctionDef) and node.name == "main")
        loop = next(node for node in ast.walk(main) if isinstance(node, ast.For)
                    and isinstance(node.target, ast.Name) and node.target.id == "ifile")
        statements = next(value for node in ast.walk(main) for _, value in ast.iter_fields(node)
                          if isinstance(value, list) and loop in value)
        index = statements.index(loop)
        #follows exotic first frame access sequence
        entry = ast.parse("def main():\n    inputfiles = files.copy()\n    times = np.arange(len(files))\n    jd_times = times.copy()\n").body[0]
        entry.body.extend(statements[index - 1:index + 3])
        namespace, status, _ = image_helpers()
        status.initializeFilenames(["000000.fits", "000001.fits", "000002.fits"])
        yy, xx = np.mgrid[:80, :90]
        pixels = 100. + 800. * np.exp(-((xx - 40.2)**2 + (yy - 35.4)**2) / 6.)
        pixels[35, 40] = np.nan  #no image has usable target core
        before = pixels.tobytes()
        reader = Mock(return_value=pixels)
        namespace.update(files=np.asarray(status.filenameList), fits=SimpleNamespace(getdata=reader),
                         exotic_UIprevTPX=40, exotic_UIprevTPY=35, log_info=Mock())
        exec(compile(ast.fix_missing_locations(ast.Module(body=[entry], type_ignores=[])), str(source), "exec"), namespace)
        original = namespace["fit_centroid"]
        log = namespace["log"]
        previous = log.level, log.propagate, list(log.handlers)
        with patch("app.exotic_process.runpy.run_module", return_value=namespace), \
             patch("app.exotic_process.report_startup") as progress:
            with self.assertRaisesRegex(NonFiniteReferenceStar, "No usable target measurement.*any retained frame"):
                run_exotic()
        self.assertEqual([call.args for call in progress.call_args_list if call.args[0] == 29],
                         [(29, f"Checking target frame {index} of 3") for index in (1, 2, 3)])
        self.assertEqual([call.args[0] for call in reader.call_args_list], status.filenameList)
        namespace["log_info"].assert_not_called()
        self.assertEqual(pixels.tobytes(), before)
        self.assertIs(namespace["fit_centroid"], original)
        self.assertEqual((log.level, log.propagate, list(log.handlers)), previous)

        #loop continues past bad leading core
        clear = pixels.copy()
        clear[35, 40] = 100. + 800. * np.exp(-((40 - 40.2)**2 + (35 - 35.4)**2) / 6.)
        reader.reset_mock(side_effect=True)
        reader.side_effect = [pixels, clear]
        namespace["log_info"].reset_mock()
        with patch("app.exotic_process.runpy.run_module", return_value=namespace), \
             patch("app.exotic_process.report_startup") as progress:
            run_exotic()
        self.assertEqual([call.args for call in progress.call_args_list if call.args[0] == 29],
                         [(29, f"Checking target frame {index} of 3") for index in (1, 2)])
        self.assertEqual(status.filename, "000001.fits")
        self.assertEqual(reader.call_count, 2)
        self.assertIn("Skipping first 1", namespace["log_info"].call_args.args[0])

    def test_import_time_basicconfig_cannot_open_a_second_log_writer(self):
        root = logging.getLogger()
        previous = list(root.handlers), root.level
        stream = io.StringIO()
        with patch("sys.stdout", stream), patch("logging.FileHandler", side_effect=AssertionError("second writer")):
            with captured_logging():
                logging.basicConfig(filename="exotic.log", level=logging.DEBUG)
                logging.warning("Current attempt is working")
                logging.getLogger("numba").debug("Compiler internals")
        self.assertEqual(stream.getvalue(), "Current attempt is working\n")
        self.assertEqual((list(root.handlers), root.level), previous)

    def test_launcher_calls_the_upstream_main_with_guard_and_restores_state(self):
        namespace, status, _ = image_helpers()
        log = logging.getLogger("exotic-launcher-test")
        original = namespace["fit_centroid"]
        namespace["log"] = log
        namespace["record"] = Mock()
        exec("def main():\n    record(fit_centroid, list(log.handlers))\n", namespace)
        previous = log.level, log.propagate, list(log.handlers)
        with patch("app.exotic_process.runpy.run_module", return_value=namespace) as load:
            run_exotic()
        load.assert_called_once_with("exotic.exotic", run_name="exotic.exotic")
        installed, handlers = namespace["record"].call_args.args
        self.assertIsNot(installed, original)
        self.assertEqual(len(handlers), len(previous[2]) + 1)
        self.assertFalse(any(isinstance(handler, logging.FileHandler) for handler in handlers))
        self.assertIs(namespace["fit_centroid"], original)
        self.assertEqual((log.level, log.propagate, list(log.handlers)), previous)

    def test_unhandled_fitting_error_has_a_traceback_and_explicit_final_summary(self):
        from exotic.api.nea import NASAExoplanetArchive
        original = NASAExoplanetArchive._tap_query
        try:
            with patch("app.exotic_process.run_exotic", side_effect=ValueError("fixture fitting failure")), \
                 patch("app.exotic_process.traceback.print_exc") as trace, patch("builtins.print") as output:
                self.assertEqual(main(), 1)
            trace.assert_called_once()
            self.assertEqual(output.call_args.args, (EXOTIC_ERROR_PREFIX + "ValueError: fixture fitting failure",))
            self.assertEqual(output.call_args.kwargs, {"flush": True})
        finally:
            NASAExoplanetArchive._tap_query = original


class LostTargetTests(unittest.TestCase):
    def test_rule_waits_for_enough_frames_then_needs_a_tenth_lost(self):
        from app.exotic_process import lost_target
        self.assertIsNone(lost_target([False] * 59, 1596))
        self.assertIn("in 60 of 60 frames", lost_target([False] * 60, 1596))
        self.assertIsNone(lost_target([True] * 55 + [False] * 5, 1596))
        self.assertIn("6 of 60", lost_target([True] * 54 + [False] * 6, 1596))
        #wasp-35 lost frames between good ones
        night = [index not in {3, 21, 32, 33, 46, 47, 49, 52, 53, 56, 59} for index in range(60)]
        self.assertIn("11 of 60", lost_target(night, 1337))
        #shorter night judged at last frame
        self.assertIsNone(lost_target([False] * 18, 20))
        self.assertIn("19 of 19", lost_target([False] * 19, 20))

    def photometry_main(self, peaks, header=None, failures=()):
        """exotic start search then per frame fits"""
        namespace, status, _ = image_helpers()
        names = [f"{index:06d}.fits" for index in range(len(peaks))]
        status.initializeFilenames(names)
        yy, xx = np.mgrid[:80, :90]
        images = [100. + peak * np.exp(-((xx - 40.2)**2 + (yy - 35.4)**2) / 6.) for peak in peaks]
        measured = []
        #defined in namespace so fit_centroid swaps
        exec("def main():\n"
             "    inputfiles = np.array(names)\n"
             "    for ifile in inputfiles[:1]:\n"
             "        plateStatus.setCurrentFilename(ifile)\n"
             "        fit_centroid(images[0], [40, 35], 0)\n"
             "    psf_data = {'target': np.zeros((len(inputfiles), 7))}\n"
             "    for i, fileName in enumerate(inputfiles):\n"
             "        plateStatus.setCurrentFilename(fileName)\n"
             "        image_header = header\n"
             "        psf_data['target'][i] = fit_centroid(images[i], [40, 35], 0)\n"
             "        if i in failures:\n"
             "            plateStatus.alignmentError()\n"
             "            psf_data['target'][i] = fit_centroid(images[i], [40, 35], 0)\n"
             "            fallback_comparisons.append(fit_centroid(images[i], [40, 35], 1))\n"
             "        fitted.append(psf_data['target'][i].copy())\n"
             "        measured.append(fileName)\n", namespace)
        namespace.update(names=names, images=images, measured=measured, fitted=[], header=header or {})
        namespace.update(failures=failures, fallback_comparisons=[])
        main = namespace["main"]
        return namespace, main, measured

    def test_failed_alignment_invalidates_even_bright_fallback_pixels(self):
        failed = [21, 22, 39]
        namespace, _, measured = self.photometry_main([800.] * 40, failures=failed)
        status = namespace["plateStatus"]
        status.setCurrentFilename(namespace["names"][20]).outOfFrameWarning(5)
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_ROOT": root}), \
                patch("app.exotic_process.runpy.run_module", return_value=namespace), patch("app.exotic_process.report_startup"):
            run_exotic()
            audit = json.loads((Path(root) / "photometry-review.json").read_text())
        self.assertEqual(len(measured), 40)
        self.assertEqual(audit["unavailable_target_frames"], [measured[i] for i in failed])
        self.assertEqual(np.where(np.isnan(np.asarray(namespace["fitted"])[:, 0]))[0].tolist(), failed)
        self.assertTrue(np.isnan(namespace["fallback_comparisons"]).all())

    def test_a_night_measuring_empty_sky_stops_once_most_frames_are_lost(self):
        from app.exotic_process import LostTarget
        namespace, main, measured = self.photometry_main([800.] * 3 + [0.] * 97)
        with patch("app.exotic_process.runpy.run_module", return_value=namespace), patch("app.exotic_process.report_startup"):
            with self.assertRaisesRegex(LostTarget, "EXOTIC lost the target star in 57 of 60 frames"):
                run_exotic()
        self.assertEqual(len(measured), 60)

    def test_a_dimmed_star_is_still_found(self):
        namespace, main, measured = self.photometry_main([800.] * 30 + [200.] * 50)
        with patch("app.exotic_process.runpy.run_module", return_value=namespace), patch("app.exotic_process.report_startup"):
            run_exotic()
        self.assertEqual(len(measured), 80)

    def test_lco_masked_cores_are_removed_without_counting_as_empty_sky(self):
        for count, masked in [(259, [37, 39, 41, 47, 48, 49, 54, 57]), (140, [31, 32, 33, 34, 35, 36, 38, 39, 40, 41, 42, 43])]:
            namespace, _, measured = self.photometry_main([800.] * count, {"ORIGIN": "LCOGT", "RLEVEL": 91})
            for index in masked:
                namespace["images"][index][35, 40] = np.nan
            with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_ROOT": root}), \
                    patch("app.exotic_process.runpy.run_module", return_value=namespace), patch("app.exotic_process.report_startup"):
                run_exotic()
                audit = json.loads((Path(root) / "photometry-review.json").read_text())
            self.assertEqual(len(measured), count)
            self.assertEqual(audit["unavailable_target_frames"], [measured[i] for i in masked])
            self.assertEqual(np.where(np.isnan(np.asarray(namespace["fitted"])[:, 0]))[0].tolist(), masked)

    def test_masked_lco_frames_do_not_dilute_real_tracking_losses(self):
        from app.exotic_process import LostTarget
        namespace, _, measured = self.photometry_main([800.] * 64 + [0.] * 16, {"ORIGIN": "LCOGT", "RLEVEL": 91})
        for i in range(2, 12):
            namespace["images"][i][35, 40] = np.nan
        with patch("app.exotic_process.runpy.run_module", return_value=namespace), patch("app.exotic_process.report_startup"):
            with self.assertRaisesRegex(LostTarget, "lost the target star in 6 of 60 frames"):
                run_exotic()
        self.assertEqual(len(measured), 70)

    def test_confirmed_dimming_is_logged_without_modifying_measured_flux(self):
        namespace, _, measured = self.photometry_main([800.] * 52 + [40.] * 8)
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_ROOT": root}), \
                patch("app.exotic_process.runpy.run_module", return_value=namespace), patch("app.exotic_process.report_startup"), \
                patch("app.exotic_process.shared_dimming", return_value=True) as check:
            run_exotic()
            audit = json.loads((Path(root) / "photometry-review.json").read_text())
        self.assertEqual(check.call_count, 8)
        self.assertEqual(audit["shared_dimming_frames"], measured[52:])
        np.testing.assert_allclose(np.asarray(namespace["fitted"])[52:, 2], 40., rtol=.01)

    def test_other_images_keep_the_original_tracking_check(self):
        from app.exotic_process import LostTarget
        namespace, _, _ = self.photometry_main([800.] * 70)
        for i in range(12, 20):
            namespace["images"][i][35, 40] = np.nan
        with patch("app.exotic_process.runpy.run_module", return_value=namespace), patch("app.exotic_process.report_startup"):
            with self.assertRaisesRegex(LostTarget, "lost the target star in 8 of 60 frames"):
                run_exotic()
