from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np
from astropy.io import fits
from fastapi import FastAPI, HTTPException, Header
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.discovery.api import SearchRequest, router
from app.discovery.archive import ArchiveError, select_products, tic_id
from app.discovery.manager import DiscoveryManager
from app.discovery.science import load_curve, search, vet_signal


class DiscoveryScientificTests(unittest.TestCase):
    def test_recovers_injected_transit_and_flags_odd_even(self):
        rng = np.random.default_rng(42)
        t = np.arange(0, 18, .01)
        f = 1 + .003 * np.sin(t / 4) + rng.normal(0, .0005, len(t))
        inside = np.abs((t - .6 + 1.6) % 3.2 - 1.6) < .06
        f[inside] -= .006
        curve = {"time": t, "raw": f, "flux": f, "error": np.full(len(t), .0005), "sector": np.ones(len(t)), "metadata": {"input_cadences": len(t), "retained_cadences": len(t)}}
        r = search([curve], {"signals": [], "checks": []}, {"period_min": 1, "period_max": 7, "trend_days": 2, "mask_known": False}, lambda *a: None)
        c = r["candidates"][0]
        self.assertAlmostEqual(c["period_days"], 3.2, delta=.01)
        self.assertAlmostEqual(c["depth_ppm"], 6000, delta=700)
        self.assertGreaterEqual(c["transits"], 5)
        self.assertGreater(c["snr"], 20)
        self.assertEqual(r["cadences"], len(t))
        f = 1 + rng.normal(0, .0005, len(t))
        f[inside] -= np.where(np.round((t[inside] - .6) / 3.2).astype(int) % 2, .01, .004)
        c = vet_signal(t, f, np.full(len(t), .0005), np.ones(len(t)), 3.2, .6, .12, {"signals": [], "checks": []})
        self.assertGreater(c["odd_even_sigma"], 3)
        self.assertIn("Odd and even transit depths differ", c["flags"])

    def test_noise_not_automatically_called_a_discovery(self):
        t = np.arange(0, 12, .02)
        f = 1 + np.random.default_rng(123).normal(0, .001, len(t))
        c = vet_signal(t, f, np.full(len(t), .001), np.ones(len(t)), 3, .5, .12,
                       {"signals": [], "checks": [{"source": "TOI", "status": "unavailable"}]})
        self.assertIn("Low transit depth SNR", c["flags"])
        self.assertIn("Some known-object catalogs could not be checked", c["flags"])

    def test_missing_baseline_is_not_reported_as_zero_depth(self):
        t = np.arange(0, 18, .01)
        distance = np.abs((t - .6 + 1.6) % 3.2 - 1.6)
        t = t[(distance < .06) | (distance > .4)]
        c = vet_signal(t, np.ones(len(t)), np.full(len(t), .001), np.ones(len(t)), 3.2, .6, .12,
                       {"signals": [], "checks": []})
        self.assertIsNone(c["depth_ppm"])
        self.assertIsNone(c["depth_error_ppm"])
        self.assertIsNone(c["snr"])
        self.assertIn("Insufficient data to measure transit depth", c["flags"])

    def test_deep_event_baseline_is_restored_after_masked_trend_fit(self):
        t = np.arange(0, 26, .002)
        distance = np.abs((t - .6 + 4.04) % 8.08 - 4.04)
        f = 1 + np.random.default_rng(19).normal(0, .001, len(t)) - .4 * np.exp(-.5 * (distance / .04) ** 2)
        curve = {"time": t, "raw": f, "flux": f, "error": np.full(len(t), .001), "sector": np.ones(len(t)),
                 "metadata": {"input_cadences": len(t), "retained_cadences": len(t)}}
        result = search([curve], {"signals": [], "checks": []},
                        {"period_min": 7, "period_max": 9, "trend_days": 2, "mask_known": False}, lambda *args: None)
        candidate = result["candidates"][0]
        self.assertAlmostEqual(candidate["period_days"], 8.08, delta=.01)
        # Mean depth across the recovered event window, not its peak depth.
        # Keeping the initial outlier mask biases this below 0.32.
        self.assertAlmostEqual(candidate["depth_ppm"], 334000, delta=10000)
        self.assertEqual(candidate["transits"], 4)

    def test_catalog_harmonics_flagged_without_excluding_additional_planets(self):
        t = np.arange(0, 20, .01)
        c = vet_signal(t, np.ones(len(t)), np.full(len(t), .001), np.ones(len(t)), 4, .5, .12,
                       {"signals": [{"name": "Known", "period": 2}], "checks": []})
        self.assertEqual(c["matches"][0]["name"], "Known")
        c = vet_signal(t, np.ones(len(t)), np.full(len(t), .001), np.ones(len(t)), 3.13, .5, .12,
                       {"signals": [{"name": "Known", "period": 2}], "checks": []})
        self.assertEqual(c["matches"], [])

    def test_fits_identity_quality_and_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lc.fits"
            n = 250
            p = fits.PrimaryHDU();p.header["TICID"] = 123;p.header["SECTOR"] = 1
            quality = np.zeros(n, dtype=int);quality[:2] = 1
            h = fits.BinTableHDU.from_columns([fits.Column(name="TIME", format="D", array=np.arange(n) / 100),
                fits.Column(name="PDCSAP_FLUX", format="D", array=np.ones(n) * 100),
                fits.Column(name="PDCSAP_FLUX_ERR", format="D", array=np.ones(n)),
                fits.Column(name="QUALITY", format="J", array=quality)])
            h.header["BJDREFI"] = 2457000;h.header["TIMESYS"] = "TDB"
            fits.HDUList([p, h]).writeto(path)
            product = {"sequence_number": 1, "provenance_name": "SPOC", "dataURL": "test", "obsid": 1}
            c = load_curve(path, product, "123")
            self.assertEqual(len(c["time"]), n - 2)
            self.assertAlmostEqual(c["time"][0], .02)
            self.assertAlmostEqual(c["flux"][0], 1)
            with self.assertRaises(ArchiveError):load_curve(path, product, "124")
            h.header["TIMESYS"] = "UTC";fits.HDUList([p,h]).writeto(path,overwrite=True)
            with self.assertRaises(ArchiveError):load_curve(path, product, "123")

    def test_no_silent_sector_loss_or_overlapping_pipeline_duplication(self):
        rows = [{"target_name": "123", "sequence_number": 1, "obsid": i, "provenance_name": source,
                 "dataURL": uri, "t_exptime": 120} for i, source, uri in [
                 (1, "QLP", "mast:HLSP/qlp/test_v01_llc.fits"), (2, "SPOC", "mast:TESS/product/test_lc.fits"),
                 (3, "TESS-SPOC", "mast:HLSP/tess-spoc/test_v1_lc.fits")]]
        with patch("app.discovery.archive.observations", return_value={"data": rows, "paging": {"pagesFiltered": 1}}):
            selected = select_products("123", [1], "auto")
            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]["provenance_name"], "SPOC")
            with self.assertRaises(ArchiveError):select_products("123", [1, 2], "auto")
        for bad in ["1;drop", "../1", "0", "-12"]:
            with self.assertRaises(ValueError):tic_id(bad)

    def test_request_limits(self):
        for fields in [{"targets": ["1"] * 4}, {"sectors": [1, 2, 3, 4, 5]}, {"sectors": [0]}, {"period_min": 5, "period_max": 1}, {"period_min": float("nan")}, {"source": "http://localhost"}]:
            with self.assertRaises(ValidationError):SearchRequest(**({"targets": ["1"], "sectors": [1]} | fields))


class DiscoveryAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"EXORELAY_WORK_ROOT": self.temp.name})
        self.env.start()
        self.owner, self.other = str(uuid4()), str(uuid4())
        self.manager = DiscoveryManager()
        app = FastAPI()
        def authorize(authorization: str = Header(default="")):
            if authorization != "Bearer test-only":raise HTTPException(401)
        app.include_router(router(self.manager, authorize))
        self.client = TestClient(app)
        self.headers = {"Authorization": "Bearer test-only"}
        self.request = {"targets": ["123"], "sectors": [1]}

    def tearDown(self):
        self.manager.stop();self.env.stop();self.temp.cleanup()

    def create(self):
        r = self.client.post(f"/discovery/{self.owner}/jobs", json=self.request, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_every_endpoint_requires_worker_auth_and_cross_owner_paths_fail(self):
        job = self.create();jid = job["id"]
        base = f"/discovery/{self.owner}"
        for route in ["/catalog", "/jobs", f"/jobs/{jid}", f"/jobs/{jid}/export"]:
            self.assertEqual(self.client.get(base + route).status_code, 401)
        for action in ["save", "cancel", "pixels"]:
            self.assertEqual(self.client.post(base + f"/jobs/{jid}", json={"action": action}).status_code, 401)
            self.assertEqual(self.client.post(f"/discovery/{self.other}/jobs/{jid}", json={"action": action}, headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(f"/discovery/{self.other}/jobs/{jid}", headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(f"/discovery/{self.other}/jobs", headers=self.headers).json(), {"jobs": []})
        self.assertEqual(self.client.get(f"/discovery/{self.other}/jobs/{jid}/export", headers=self.headers).status_code, 404)
        self.assertEqual(self.client.delete(f"/discovery/{self.other}/jobs/{jid}", headers=self.headers).status_code, 404)

    def test_idempotent_create_and_cancellation(self):
        job = self.create()
        duplicate = self.create()
        self.assertEqual(job["id"], duplicate["id"])
        r = self.client.post(f"/discovery/{self.owner}/jobs", headers=self.headers, json={"targets": ["456"], "sectors": [1]})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.client.delete(f"/discovery/{self.owner}/jobs/{job['id']}", headers=self.headers).status_code, 422)
        r = self.client.post(f"/discovery/{self.owner}/jobs/{job['id']}", headers=self.headers, json={"action": "cancel"})
        self.assertEqual(r.json()["state"], "cancelled")
        self.assertEqual(self.client.delete(f"/discovery/{self.owner}/jobs/{job['id']}", headers=self.headers).status_code, 200)

    def test_restart_requeues_and_reductions_have_priority(self):
        job = self.create()
        directory = self.manager.directory(self.owner, job["id"])
        state = json.loads((directory / "job.json").read_text());state["state"] = "running"
        (directory / "job.json").write_text(json.dumps(state))
        self.manager.busy = lambda: True
        with patch("app.discovery.manager.subprocess.Popen") as process:
            self.manager.start()
            self.assertEqual(self.manager.status(self.owner, job["id"])["state"], "queued")
            self.manager.stopping.wait(.9)
            process.assert_not_called()
            self.manager.stop()



class DiscoveryTceTests(unittest.TestCase):
    def test_tce_identity_namespace_and_time_reference(self):
        from app.discovery.archive import parse_tce_xml
        content = b'''<dv:dvTargetResults xmlns:dv="http://www.nasa.gov/2018/TESS/DV" ticId="123" sectorsObserved="01"><dv:planetResults planetNumber="1"><dv:allTransitsFit><dv:modelParameters><dv:modelParameter name="orbitalPeriodDays" value="3.2"/><dv:modelParameter name="transitEpochBtjd" value="1326.5"/></dv:modelParameters></dv:allTransitsFit></dv:planetResults></dv:dvTargetResults>'''
        signal = parse_tce_xml(content, "123")[0]
        self.assertEqual(signal["period"], 3.2)
        self.assertEqual(signal["epoch"], 2458326.5)
        self.assertEqual(signal["name"], "TCE 123.1")
        self.assertEqual(signal["sectors_observed_raw"], "01")
        with self.assertRaises(ArchiveError):parse_tce_xml(content, "124")
        with self.assertRaises(ArchiveError):parse_tce_xml(b'<!DOCTYPE xml>'+content, "123")
        with self.assertRaises(ArchiveError):parse_tce_xml(b'not xml', "123")

class DiscoveryLifecycleTests(DiscoveryAPITests):
    def test_process_launch_failure_does_not_leave_a_running_job(self):
        job = self.create()
        with patch("app.discovery.manager.subprocess.Popen", side_effect=OSError("test-only")), self.assertLogs(level="ERROR"):
            self.manager._run(self.manager.directory(self.owner, job["id"]) / "job.json")
        self.assertEqual(self.manager.status(self.owner, job["id"])["state"], "failed")

    def test_running_search_pauses_and_resumes_for_reductions(self):
        from app.discovery.archive import atomic_json
        import signal
        job = self.create()
        directory = self.manager.directory(self.owner, job["id"])
        class Process:
            pid = 123456
            polls = 0
            def poll(self):
                self.polls += 1
                return None if self.polls < 7 else 0
        def launch(*args, **kwargs):
            atomic_json(directory / "outcome.json", {"state": "complete", "message": "test complete"})
            return Process()
        self.manager.busy = iter([True, False, False]).__next__
        with patch("app.discovery.manager.subprocess.Popen", side_effect=launch), patch("app.discovery.manager.os.killpg") as signals, patch.object(self.manager.stopping, "wait", return_value=False):
            self.manager._run(directory / "job.json")
        self.assertIn(((123456, signal.SIGSTOP),), signals.call_args_list)
        self.assertIn(((123456, signal.SIGCONT),), signals.call_args_list)
        self.assertEqual(self.manager.status(self.owner, job["id"])["state"], "complete")

    def test_save_and_export_preserve_candidate_and_provenance(self):
        from app.discovery.archive import atomic_json
        import io, zipfile
        job = self.create();directory = self.manager.directory(self.owner, job["id"])
        self.manager.cancel(self.owner, job["id"])
        atomic_json(directory / "result-123.json", {"tic": "123", "candidates": [{"rank": 1}], "products": [{"uri": "mast:TESS/product/example_lc.fits", "sha256": "test-hash"}]})
        (directory / "curve-123.csv").write_text("time_btjd,flux\n1,1\n")
        base = f"/discovery/{self.owner}/jobs/{job['id']}"
        result = self.client.post(base, headers=self.headers, json={"action": "save", "tic": "123", "rank": 1, "disposition": "follow-up", "notes": "Check another sector"})
        self.assertEqual(result.status_code, 200)
        exported = self.client.get(base + "/export", headers=self.headers)
        self.assertEqual(exported.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            data = json.loads(archive.read("search.json"))
            self.assertEqual(data["saved"]["123:1"]["notes"], "Check another sector")
            self.assertEqual(data["results"][0]["products"][0]["sha256"], "test-hash")
            self.assertIn("TIC-123.csv", archive.namelist())

if __name__ == "__main__":
    unittest.main()
