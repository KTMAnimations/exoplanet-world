"""Integration contracts for local-first solving; real-image gates live in the benchmark."""
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS

from app import astap, local_astrometry
from app.astrometry import PlateSolver


class LocalSolverChainTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.dataset = self.root / "dataset"
        self.dataset.mkdir()
        fits.writeto(self.dataset / "science.fits", np.ones((960, 1280)))
        self.service = PlateSolver()
        self.patches = [patch("app.astap.configuration", return_value=(Path("astap"), self.root)),
                        patch("app.local_astrometry.configuration", return_value=(Path("solve-field"), self.root)),
                        patch("app.preview.reference_position", return_value={"ra": 15., "dec": 20.}),
                        patch("app.preview.reference_chart", return_value={"ra": 15., "dec": 20.}),
                        patch.dict("os.environ", {"ASTROMETRY_API_KEY": ""})]
        for item in self.patches:
            item.start()
        wcs = WCS(naxis=2)
        wcs.wcs.crpix = [640.5, 480.5]
        wcs.wcs.cdelt = [-.005, .005]
        wcs.wcs.crval = [15., 20.]
        wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        header = wcs.to_header()
        header["IMAGEW"], header["IMAGEH"] = 1280, 960
        buffer = io.BytesIO()
        fits.PrimaryHDU(header=header).writeto(buffer)
        self.wcs_bytes = buffer.getvalue()

    def tearDown(self):
        self.service.shutdown()
        for item in reversed(self.patches):
            item.stop()
        self.temporary.cleanup()

    def run_solve(self, solver="auto", **kwargs):
        with patch.object(self.service.executor, "submit") as submit:
            self.service.start(self.dataset, calibrated=False, planet_name="WASP-12 b", solver=solver, **kwargs)
        self.service._solve(*submit.call_args.args[1:])
        return json.loads(self.service._path(self.dataset).read_text())

    def test_astap_first_uses_planet_hint_and_needs_no_network_key(self):
        with patch("app.astap.solve", return_value=self.wcs_bytes) as first, \
                patch("app.local_astrometry.solve") as fallback, patch("app.astrometry.requests.Session") as network:
            result = self.run_solve()
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["solver"], "astap")
        self.assertEqual(first.call_args.args[4]["center_ra"], 15.)
        self.assertEqual(first.call_args.kwargs["timeout_seconds"], 30)
        fallback.assert_not_called()
        network.assert_not_called()

    def test_astap_failure_falls_back_to_local_without_uploading(self):
        with patch("app.astap.solve", side_effect=astap.AstapError("No ASTAP match")), \
                patch("app.local_astrometry.solve", return_value=self.wcs_bytes) as fallback, \
                patch("app.astrometry.requests.Session") as network:
            result = self.run_solve()
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["solver"], "local-astrometry.net")
        self.assertEqual(fallback.call_args.args[4]["center_dec"], 20.)
        network.assert_not_called()

    def test_small_image_skips_astap_warning_path_and_solves_locally(self):
        fits.writeto(self.dataset / "science.fits", np.ones((500, 650)), overwrite=True)
        with patch("app.astap.solve") as first, patch("app.local_astrometry.solve", return_value=self.wcs_bytes) as fallback:
            result = self.run_solve()
        first.assert_not_called()
        fallback.assert_called_once()
        self.assertEqual(result["solver"], "local-astrometry.net")
        self.assertIn("minimum", result["astap_skip_reason"])

    def test_local_only_is_available_without_astap_or_key_and_never_switches_services(self):
        with patch("app.astap.configuration", return_value=None), \
                patch("app.local_astrometry.solve", side_effect=local_astrometry.LocalAstrometryError("No local match")), \
                patch("app.astrometry.requests.Session") as network:
            result = self.run_solve("local-astrometry.net", api_key="unused-key")
        self.assertEqual(result["state"], "failed")
        self.assertIn("No local match", result["message"])
        network.assert_not_called()

    def test_cancellation_never_starts_fallback(self):
        with patch("app.astap.solve", side_effect=InterruptedError), patch("app.local_astrometry.solve") as fallback, \
                patch("app.astrometry.requests.Session") as network:
            self.run_solve()
        fallback.assert_not_called()
        network.assert_not_called()

    def test_full_chain_remote_no_match_without_optional_log_is_terminal(self):
        def response(payload):
            result = MagicMock()
            result.json.return_value = payload
            return result
        client = MagicMock()
        client.__enter__.return_value = client
        client.post.side_effect = [response({"session": "secret"}), response({"subid": 1}), response({"subid": 2})]
        client.get.side_effect = [response({"jobs": [3], "processing_finished": True}), response({"status": "failure"}),
                                  response({"jobs": [4], "processing_finished": True}), response({"status": "failure"})]
        with patch("app.astap.solve", side_effect=astap.AstapError("No ASTAP match")), \
                patch("app.local_astrometry.solve", side_effect=local_astrometry.LocalAstrometryError("No local match")), \
                patch("app.astrometry.requests.Session", return_value=client), \
                patch("app.astrometry.solver_log", return_value=None), \
                patch("app.astrometry.detected_sources_preview", return_value=None):
            result = self.run_solve(api_key="secret")
        self.assertEqual(result["state"], "failed")
        self.assertIsNone(result["error_stage"])
        self.assertIn("No matching star field", result["message"])
        self.assertNotIn("secret", json.dumps(result))

    def test_network_retry_checks_remaining_budget_and_does_not_reset_it(self):
        import requests
        clock = [100.]
        def response(payload):
            result = MagicMock()
            result.json.return_value = payload
            return result
        client = MagicMock()
        client.__enter__.return_value = client
        client.post.side_effect = [response({"session": "secret"}), response({"subid": 1})]
        def timeout(*args, **kwargs):
            self.assertLessEqual(sum(kwargs["timeout"]), 1.)
            clock[0] += 2
            raise requests.Timeout("secret")
        client.get.side_effect = timeout
        with patch("app.astrometry.SOLVE_BUDGET_SECONDS", 1), \
                patch("app.astrometry.time.monotonic", side_effect=lambda: clock[0]), \
                patch("app.astrometry.requests.Session", return_value=client):
            result = self.run_solve("astrometry.net", api_key="secret")
        self.assertEqual(client.get.call_count, 1)
        self.assertIsNone(result["error_stage"])
        self.assertIn("total", result["message"])

    def test_expired_overall_budget_starts_no_engine_or_network_request(self):
        with patch("app.astrometry.SOLVE_BUDGET_SECONDS", 0), patch("app.astap.solve") as first, \
                patch("app.local_astrometry.solve") as fallback, patch("app.astrometry.requests.Session") as network:
            result = self.run_solve()
        self.assertEqual(result["state"], "failed")
        self.assertIn("total", result["message"])
        first.assert_not_called()
        fallback.assert_not_called()
        network.assert_not_called()

    def test_saved_wcs_is_reused_only_for_verified_unchanged_calibration_geometry(self):
        with patch("app.astap.solve", return_value=self.wcs_bytes):
            self.run_solve()
        self.service.catalog_executor.shutdown(wait=True)
        digest = json.loads(self.service._path(self.dataset).read_text())["wcs_sha256"]
        with patch("app.astrometry.calibrate_reference", return_value=(self.dataset / "science.fits", {"resampled": False})), \
                patch.object(self.service.executor, "submit") as submit:
            result = self.service.start(self.dataset, calibrated=True, planet_name="WASP-12 b")
        self.assertTrue(result["calibrated"])
        self.assertEqual(result["wcs_sha256"], digest)
        submit.assert_not_called()
        with patch.object(self.service.executor, "submit") as submit:
            result = self.service.start(self.dataset, calibrated=False, planet_name="WASP-12 b", force=True)
        self.assertEqual(result["state"], "queued")
        submit.assert_called_once()
        self.service.cancel_all(self.dataset)

    def test_resampled_calibration_requires_a_new_solution(self):
        with patch("app.astap.solve", return_value=self.wcs_bytes):
            self.run_solve()
        self.service.catalog_executor.shutdown(wait=True)
        with patch("app.astrometry.calibrate_reference", return_value=(self.dataset / "science.fits", {"resampled": True})), \
                patch.object(self.service.executor, "submit") as submit:
            result = self.service.start(self.dataset, calibrated=True, planet_name="WASP-12 b")
        self.assertEqual(result["state"], "queued")
        self.assertFalse(result["geometry_preserved"])
        submit.assert_called_once()
        self.service.cancel_all(self.dataset)

    def test_slow_success_diagnostics_do_not_delay_solution_or_catalog(self):
        def response(payload=None, content=b""):
            result = MagicMock()
            result.json.return_value = payload
            result.content = content
            return result
        client = MagicMock()
        client.__enter__.return_value = client
        client.post.side_effect = [response({"session": "secret"}), response({"subid": 1})]
        client.get.side_effect = [response({"jobs": [2]}), response({"status": "success"}), response(content=self.wcs_bytes)]
        began, release = Event(), Event()
        def slow_log(*args):
            began.set()
            release.wait(2)
            return "Optional log"
        try:
            with patch("app.astrometry.requests.Session", return_value=client), \
                    patch("app.astrometry.solver_log", side_effect=slow_log), \
                    patch("app.astrometry.detected_sources_preview", return_value=None):
                started = time.monotonic()
                result = self.run_solve("astrometry.net", api_key="secret")
                self.assertLess(time.monotonic() - started, .5)
                self.assertEqual(result["state"], "succeeded")
                self.assertTrue(began.wait(1))
                self.service.catalog_executor.shutdown(wait=True)
                saved = json.loads(self.service._path(self.dataset).read_text())
                self.assertEqual(saved["catalog_state"], "ready")
                self.assertEqual(len(saved["markers"]), 1)
                release.set()
                self.service.diagnostics_executor.shutdown(wait=True)
        finally:
            release.set()


if __name__ == "__main__":
    unittest.main()
