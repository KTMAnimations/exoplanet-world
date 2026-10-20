import ast
import importlib.util
import io
import logging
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
from app.exotic_process import EXOTIC_ERROR_PREFIX, captured_logging, main, run_exotic


def image_helpers():
    # Exercise the installed, pinned EXOTIC functions without CLI imports that
    # update external databases. These are its original fitting/photometry bodies.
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
        # A bad pixel in a fitting-window wing, as in the real Na_D frame 34.
        broken[25, 28] = np.nan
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
        # EXOTIC's native target badmask excludes the missing measurement.
        badmask = np.isnan(centers[:, 0]) | (centers[:, 0] == 0) | (np.asarray(fluxes) == 0) | np.isnan(fluxes)
        np.testing.assert_array_equal(badmask, [False, True, False])
        self.assertTrue(self.status.statusByFilename["000001.fits"]["masked_target"])
        np.testing.assert_array_equal(broken, before)

    def test_comparison_failure_is_local_logged_once_and_does_not_erase_other_stars(self):
        self.image[25, 28] = np.inf
        first = self.fit(self.image, [40, 35], 2)
        again = self.fit(self.image, [40, 35], 2)
        self.assertTrue(np.isnan(first).all() and np.isnan(again).all())
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("masked_comp2", self.status.statusByFilename["000001.fits"])
        # An invalid pixel outside this window does not change the fitter.
        np.testing.assert_array_equal(self.fit(self.image, [65, 55], 1), self.original(self.image, [65, 55], 1))

    def test_first_image_fails_clearly_instead_of_poisoning_aperture_initialization(self):
        self.status.setCurrentFilename("000000.fits")
        self.image[25, 28] = np.nan
        for index in (0, 1):
            with self.assertRaisesRegex(NonFiniteReferenceStar, "Exclude the earliest frame"):
                self.fit(self.image, [40, 35], index)

    def test_guard_honors_upstream_custom_box_argument(self):
        self.image[25, 28] = np.nan
        # A smaller explicit window excludes the invalid wing pixel.
        psf = self.helpers["gaussian_psf"]
        np.testing.assert_array_equal(self.fit(self.image, [40, 35], 0, psf, 5), self.original(self.image, [40, 35], 0, psf, 5))


class LauncherTests(unittest.TestCase):
    def test_masked_reference_error_survives_the_pinned_initial_target_search(self):
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        main = next(node for node in ast.parse(source.read_text()).body
                    if isinstance(node, ast.FunctionDef) and node.name == "main")
        loop = next(node for node in ast.walk(main) if isinstance(node, ast.For)
                    and isinstance(node.target, ast.Name) and node.target.id == "ifile")
        statements = next(value for node in ast.walk(main) for _, value in ast.iter_fields(node)
                          if isinstance(value, list) and loop in value)
        index = statements.index(loop)
        # Use EXOTIC's actual inc/try/except/slicing/first-frame access sequence.
        entry = ast.parse("def main():\n    inputfiles = files.copy()\n    times = np.arange(len(files))\n    jd_times = times.copy()\n").body[0]
        entry.body.extend(statements[index - 1:index + 3])
        namespace, status, _ = image_helpers()
        status.initializeFilenames(["000000.fits", "000001.fits", "000002.fits"])
        yy, xx = np.mgrid[:80, :90]
        pixels = 100. + 800. * np.exp(-((xx - 40.2)**2 + (yy - 35.4)**2) / 6.)
        pixels[33, 32] = np.nan  # Persistent bad pixel beside the real target.
        before = pixels.tobytes()
        reader = Mock(return_value=pixels)
        namespace.update(files=np.asarray(status.filenameList), fits=SimpleNamespace(getdata=reader),
                         exotic_UIprevTPX=40, exotic_UIprevTPY=35, log_info=Mock())
        exec(compile(ast.fix_missing_locations(ast.Module(body=[entry], type_ignores=[])), str(source), "exec"), namespace)
        original = namespace["fit_centroid"]
        log = namespace["log"]
        previous = log.level, log.propagate, list(log.handlers)
        with patch("app.exotic_process.runpy.run_module", return_value=namespace):
            with self.assertRaisesRegex(NonFiniteReferenceStar, "000000.fits.*Exclude the earliest frame"):
                run_exotic()
        reader.assert_called_once_with("000000.fits")
        namespace["log_info"].assert_not_called()
        self.assertEqual(pixels.tobytes(), before)
        self.assertIs(namespace["fit_centroid"], original)
        self.assertEqual((log.level, log.propagate, list(log.handlers)), previous)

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
            output.assert_called_once_with(EXOTIC_ERROR_PREFIX + "ValueError: fixture fitting failure", flush=True)
        finally:
            NASAExoplanetArchive._tap_query = original
