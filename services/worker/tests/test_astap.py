import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from threading import Event, Timer
from unittest.mock import patch

import numpy as np
from astropy.io import fits
from astropy.wcs import Sip, WCS

from app import astap
from app.astrometry import PlateSolver
from app.reference_context import reference_context


class AstapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.catalog = self.root / "catalog"; self.catalog.mkdir()
        (self.catalog / "d50_0101.1476").write_bytes(b"fixture")
        self.executable = self.root / "astap_cli"
        self.fixture = self.root / "fixture.wcs"
        wcs = WCS(naxis=2)
        wcs.wcs.crpix = [40, 30]; wcs.wcs.cdelt = [-.005, .005]
        wcs.wcs.crval = [15, 20]; wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        header = fits.Header({"SIMPLE": True, "BITPIX": -32, "NAXIS": 2, "NAXIS1": 80, "NAXIS2": 60})
        header.extend(wcs.to_header())
        header.tofile(self.fixture)
        self.program = f"#!{sys.executable}\n" + """
import json, os, sys, shutil
from pathlib import Path
args = sys.argv[1:]
image = Path(args[args.index('-f') + 1])
Path(os.environ['ASTAP_TEST_ARGS']).write_text(json.dumps(args))
shutil.copyfile(os.environ['ASTAP_TEST_WCS'], image.with_suffix('.wcs'))
print('Solution found')
"""
        self.executable.write_text(self.program); self.executable.chmod(0o755)
        self.environment = patch.dict(os.environ, {"EXOPLANET_WORLD_ASTAP_EXE": str(self.executable),
            "EXOPLANET_WORLD_ASTAP_CATALOG": str(self.catalog), "ASTAP_TEST_WCS": str(self.fixture),
            "ASTAP_TEST_ARGS": str(self.root / "args.json")})
        self.environment.start()
        buffer = io.BytesIO()
        fits.PrimaryHDU(np.ones((60, 80), dtype=np.float32)).writeto(buffer)
        self.content = buffer.getvalue()

    def tearDown(self):
        self.environment.stop(); self.temp.cleanup()

    def test_cli_units_wcs_validation_logs_and_temporary_cleanup(self):
        logs = []
        result = astap.solve(self.content, self.root, 80, 60,
            {"scale_est": 18, "center_ra": 15, "center_dec": 20, "radius": 2}, Event(), logs.append)
        args = json.loads((self.root / "args.json").read_text())
        self.assertEqual(float(args[args.index("-fov") + 1]), .3)
        self.assertEqual(float(args[args.index("-ra") + 1]), 1)
        self.assertEqual(float(args[args.index("-spd") + 1]), 110)
        self.assertNotIn("-update", args)
        self.assertFalse(list(self.root.glob(".astap-*")))
        self.assertIn("Solution found", logs[-1])
        with fits.open(io.BytesIO(result)) as hdul:
            self.assertIsNone(hdul[0].data)
            self.assertEqual(hdul[0].header["IMAGEW"], 80)
            self.assertTrue(WCS(hdul[0].header).has_celestial)

    def test_small_image_warning_and_wrong_dimensions_never_count_as_success(self):
        self.executable.write_text(self.program.replace("Solution found", "Warning, small image dimensions!!"))
        with self.assertRaisesRegex(astap.AstapError, "too small"):
            astap.solve(self.content, self.root, 80, 60, {}, Event(), lambda _: None)
        self.executable.write_text(self.program)
        with self.assertRaisesRegex(astap.AstapError, "different image"):
            astap.solve(self.content, self.root, 81, 60, {}, Event(), lambda _: None)

    def test_sip_distortion_is_retained_and_pathological_output_is_rejected(self):
        wcs = WCS(naxis=2)
        wcs.wcs.crpix = [40.5, 30.5]
        wcs.wcs.cdelt = [-.005, .005]
        wcs.wcs.crval = [15, 20]
        wcs.wcs.ctype = ["RA---TAN-SIP", "DEC--TAN-SIP"]
        a, b = np.zeros((3, 3)), np.zeros((3, 3))
        a[2, 0], b[0, 2] = 1e-5, -2e-5
        wcs.sip = Sip(a, b, None, None, wcs.wcs.crpix)
        header = fits.Header.fromfile(self.fixture)
        header.extend(wcs.to_header(relax=True), update=True)
        header.tofile(self.fixture, overwrite=True)
        result = astap.solve(self.content, self.root, 80, 60, {}, Event(), lambda _: None)
        with fits.open(io.BytesIO(result)) as hdul:
            restored = WCS(hdul[0].header)
            self.assertIsNotNone(restored.sip)
            self.assertAlmostEqual(restored.sip.a[2, 0], 1e-5)
            points = np.array([[0, 0], [39.5, 29.5], [79, 59]])
            np.testing.assert_allclose(restored.all_pix2world(points, 0), wcs.all_pix2world(points, 0), atol=1e-10)
        header["A_2_0"] = 1e4
        header.tofile(self.fixture, overwrite=True)
        with self.assertRaises(astap.AstapError):
            astap.solve(self.content, self.root, 80, 60, {}, Event(), lambda _: None)

    def test_singular_matrix_is_not_repaired_into_success(self):
        header = fits.Header.fromfile(self.fixture)
        for key in ("CD1_1", "CD1_2", "CD2_1", "CD2_2"):
            header[key] = 0.
        header.tofile(self.fixture, overwrite=True)
        with self.assertRaises(astap.AstapError):
            astap.solve(self.content, self.root, 80, 60, {}, Event(), lambda _: None)

    def test_real_astap_header_only_format_uses_centered_reference_pixel(self):
        header = fits.Header.fromfile(self.fixture)
        header["NAXIS"] = 0
        del header["NAXIS1"]; del header["NAXIS2"]
        header["CRPIX1"] = 40.5; header["CRPIX2"] = 30.5
        header.tofile(self.fixture, overwrite=True)
        result = astap.solve(self.content, self.root, 80, 60, {}, Event(), lambda _: None)
        with fits.open(io.BytesIO(result)) as hdul:
            self.assertEqual(hdul[0].header["IMAGEW"], 80)
        header["CRPIX1"] = 45.5
        header.tofile(self.fixture, overwrite=True)
        with self.assertRaisesRegex(astap.AstapError, "different image"):
            astap.solve(self.content, self.root, 80, 60, {}, Event(), lambda _: None)

    def test_cancellation_terminates_child_and_removes_temporary_files(self):
        self.executable.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
        event = Event(); timer = Timer(.5, event.set); timer.start()
        try:
            with self.assertRaises(InterruptedError):
                astap.solve(self.content, self.root, 80, 60, {}, event, lambda _: None)
        finally:
            timer.join()
        self.assertFalse(list(self.root.glob(".astap-*")))

    def test_expired_budget_never_launches_astap(self):
        with patch("app.astap.subprocess.Popen") as process:
            with self.assertRaisesRegex(astap.AstapError, "time limit"):
                astap.solve(self.content, self.root, 80, 60, {}, Event(), lambda _: None, timeout_seconds=0)
        process.assert_not_called()

    def test_local_success_needs_no_api_key_and_keeps_original_fits_unchanged(self):
        dataset = self.root / "dataset"; dataset.mkdir()
        source = dataset / "original.fits"; source.write_bytes(self.content)
        service = PlateSolver()
        try:
            with patch.dict(os.environ, {"ASTROMETRY_API_KEY": ""}), \
                    patch("app.preview.reference_position", return_value={"ra": 15., "dec": 20.}), \
                    patch("app.preview.reference_chart", return_value={"ra": 15., "dec": 20.}), patch("app.astrometry.requests.Session") as nova:
                started = service.start(dataset, calibrated=False, planet_name="WASP-12 b", solver="auto")
                self.assertTrue(started["astap_configured"])
                service.shutdown(wait=True)
                result = service.status(dataset, planet_name="WASP-12 b")
                self.assertEqual(result["state"], "succeeded")
                self.assertEqual(result["solver"], "astap")
                self.assertEqual(len(result["markers"]), 1)
                nova.assert_not_called()
                self.assertEqual(source.read_bytes(), self.content)
        finally:
            service.shutdown(wait=True)

    def test_auto_fallback_uses_nova_but_explicit_astap_failure_does_not(self):
        dataset = self.root / "dataset"; dataset.mkdir()
        (dataset / "original.fits").write_bytes(self.content)
        for mode, expected in [("auto", True), ("astap", False)]:
            service = PlateSolver()
            try:
                with patch.object(service.executor, "submit") as submit:
                    service.start(dataset, calibrated=False, planet_name="WASP-12 b", solver=mode, api_key="fixture-key")
                args = submit.call_args.args[1:]
                with patch("app.preview.reference_position", return_value={}), patch("app.astap.solve", side_effect=astap.AstapError("ASTAP could not match this star field.")), patch("app.astrometry.requests.Session", side_effect=RuntimeError("network fixture")) as nova:
                    service._solve(*args)
                self.assertEqual(nova.called, expected)
                result = service.status(dataset, planet_name="WASP-12 b")
                self.assertEqual(result["state"], "failed")
                if expected:
                    self.assertTrue(any("Falling back" in entry["message"] for entry in result["progress"]))
            finally:
                service.shutdown(wait=True)


if __name__ == "__main__":
    unittest.main()
