"""Live diagnostic writes must survive progress and respect cancelled runs."""
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, Thread
from unittest.mock import MagicMock, patch

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS

from app.astrometry import PlateSolver


class SolverLiveLogTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.dataset = self.root / "dataset"
        self.dataset.mkdir()
        fits.writeto(self.dataset / "science.fits", np.ones((60, 80)))
        self.service = PlateSolver()

    def tearDown(self):
        self.service.shutdown()
        self.temporary.cleanup()

    @staticmethod
    def response(payload=None, content=b""):
        result = MagicMock()
        result.json.return_value = payload
        result.content = content
        return result

    def test_async_live_log_survives_next_poll_and_saved_solution(self):
        log_saved = Event()
        test = self

        class PollEvent(Event):
            """Advance to the next poll only after diagnostics really save."""
            def wait(self, timeout=None):
                if not self.is_set():
                    test.assertTrue(log_saved.wait(2), "Background diagnostic was never saved")
                return self.is_set()

        event = PollEvent()
        wcs = WCS(naxis=2)
        wcs.wcs.crpix = [40.5, 30.5]
        wcs.wcs.cdelt = [-.005, .005]
        wcs.wcs.crval = [15., 20.]
        wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        header = wcs.to_header()
        header["IMAGEW"], header["IMAGEH"] = 80, 60
        buffer = io.BytesIO()
        fits.PrimaryHDU(header=header).writeto(buffer)
        client = MagicMock()
        client.__enter__.return_value = client
        client.post.side_effect = [self.response({"session": "fixture-session"}), self.response({"subid": 1})]
        path = self.service._path(self.dataset)
        polls = [0]

        def get(url, **kwargs):
            if "/submissions/" in url:
                polls[0] += 1
                return self.response({"jobs": [2]})
            if "/api/jobs/" in url:
                if polls[0] == 1:
                    return self.response({"status": "solving"})
                # The main solver has already saved the next submission poll.
                # This is precisely where a stale payload used to erase logs.
                saved = json.loads(path.read_text())
                self.assertEqual(saved.get("solver_log"), "Live progress")
                self.assertEqual(saved.get("log_job_id"), 2)
                return self.response({"status": "success"})
            return self.response(content=buffer.getvalue())

        client.get.side_effect = get
        original_write = self.service._write

        def observe_write(destination, payload):
            original_write(destination, payload)
            if payload.get("solver_log") == "Live progress":
                log_saved.set()

        with patch("app.astap.configuration", return_value=None), \
                patch("app.local_astrometry.configuration", return_value=None), \
                patch("app.preview.reference_position", return_value={}), \
                patch("app.preview.reference_chart", return_value={"ra": 15., "dec": 20.}), \
                patch("app.astrometry.Event", return_value=event), \
                patch("app.astrometry.requests.Session", return_value=client), \
                patch("app.astrometry.solver_log", return_value="Live progress"), \
                patch.object(self.service, "_success_diagnostics"), \
                patch.object(self.service, "_write", side_effect=observe_write), \
                patch.object(self.service.executor, "submit") as submit:
            self.service.start(self.dataset, calibrated=False, planet_name="WASP-12 b",
                               solver="astrometry.net", api_key="fixture-key")
            self.service._solve(*submit.call_args.args[1:])
            self.service.catalog_executor.shutdown(wait=True)
            self.service.diagnostics_executor.shutdown(wait=True)
        result = json.loads(path.read_text())
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["solver_log"], "Live progress")
        self.assertEqual(result["log_job_id"], 2)
        self.assertEqual(polls[0], 2)

    def test_cancelled_inflight_live_log_cannot_replace_cancelled_state(self):
        path = self.service._path(self.dataset)
        event, began, release = Event(), Event(), Event()
        payload = {"state": "solving", "solver": "astrometry.net", "job_id": 2,
                   "job_status": "solving", "started_at": time.time()}
        self.service.tasks[path] = event
        self.service._write(path, payload)

        def slow_log(*args):
            began.set()
            release.wait(2)
            return "Late diagnostic"

        with patch("app.astrometry.solver_log", side_effect=slow_log), \
                patch("app.astrometry.requests.Session"):
            thread = Thread(target=self.service._live_log, args=(path, 2, event, ()))
            thread.start()
            try:
                self.assertTrue(began.wait(2))
                event.set()
                self.service._write(path, {**payload, "state": "cancelled", "message": "Stopped"})
            finally:
                release.set()
                thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        result = json.loads(path.read_text())
        self.assertEqual(result["state"], "cancelled")
        self.assertEqual(result["message"], "Stopped")
        self.assertNotIn("solver_log", result)


if __name__ == "__main__":
    unittest.main()
