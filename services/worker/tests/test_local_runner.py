"""Exercise the real loopback API and scientific preparation, without external catalog/fitting calls."""
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

import numpy as np
from astropy.io import fits
from fastapi.testclient import TestClient
from PIL import Image

from app.models import JobState, QualityMetrics, ReductionResult
from app.runner import inspect_observation, _artifacts
from app.store import JobStore
from local_runner.app import create_app
from local_runner.cloud import CloudError
from test_report_refit import report_text


class LocalRunnerTests(unittest.TestCase):
    def test_planet_recommendation_uses_the_shared_authenticated_endpoint(self):
        body = {"name": "TRAPPIST-1", "times": [], "metadata": [{"key": "GROUPID", "value": "06-26_T1e"}]}
        payload = {"recommendation": {"name": "TRAPPIST-1 e", "confidence": "medium"}}
        with patch.object(self.cloud, "request", return_value=payload) as lookup:
            response = self.client.post("/api/planet-transit-window", json=body)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), payload)
            lookup.assert_called_once_with("POST", "/api/planet-transit-window", json=body, timeout=35)

    def test_candidate_autofill_uses_the_same_public_catalog_mapping_without_sending_local_inputs(self):
        payload = {"planet": "TOI-7094.01", "values": {"Orbital Period (days)": 2.1125062}, "sources": {}, "warnings": []}
        with patch.object(self.cloud, "request", return_value=payload) as lookup:
            response = self.client.get("/api/candidate-parameters?name=TOI-7094.01")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), payload)
            lookup.assert_called_once_with("GET", "/api/candidate-parameters?name=TOI-7094.01", authenticated=False, timeout=25)
            lookup.reset_mock()
            self.assertEqual(self.client.get("/api/candidate-parameters?name=TOI-7094").status_code, 422)
            lookup.assert_not_called()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for name in ("work", "data", "static"):
            (self.root / name).mkdir()
        (self.root / "static/index.html").write_text("<!doctype html><div id='root'></div>")
        self.env = patch.dict(os.environ, {"EXORELAY_WORK_ROOT": str(self.root / "work"), "EXORELAY_DATA_ROOT": str(self.root / "data"),
            "EXORELAY_WORKER_TOKEN": "test-only-private-token", "EXORELAY_MIN_FREE_BYTES": "0"})
        self.env.start()
        from app import main
        self.worker = main
        self.store = JobStore()
        self.store_patch = patch.object(main, "store", self.store)
        self.store_patch.start()
        self.app = create_app(self.root, "https://example.test", 8765, worker=main, static=self.root / "static")
        self.cloud = self.app.state.cloud
        self.cloud.connection.update(user={"id": str(uuid4()), "observerCode": "TEST"}, token="t" * 43)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"})
        self.client.get("/")

    def tearDown(self):
        for job in list(self.worker.executions.jobs):
            self.worker.executions.cancel(job)
        for folder in (self.root / "work").glob("*/dataset"):
            self.worker.frame_preparation.cancel(folder)
        self.client.close()
        self.store_patch.stop()
        self.env.stop()
        self.temp.cleanup()

    def upload(self, frames=3):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            for index in range(frames):
                image = io.BytesIO()
                header = fits.Header({"OBJECT": "CoRoT-2", "TELESCOP": "Cecilia", "DATE-OBS": f"2019-08-23T04:2{index}:33",
                    "XBINNING": 2, "YBINNING": 2, "FILTER": "clear", "EXPTIME": 60})
                fits.writeto(image, np.arange(12000, dtype=np.float32).reshape(100, 120) + index, header)
                archive.writestr(f"science/{index}.fits", image.getvalue())
        result = self.client.post("/api/jobs", content=content.getvalue(), headers={"x-file-name": "stars.zip"})
        self.assertEqual(result.status_code, 202, result.text)
        job_id = result.json()["job"]["id"]
        self.wait_for(job_id, {"ready"})
        return job_id, content.getvalue()

    def wait_for(self, job_id, states):
        for _ in range(150):
            record = self.client.get(f"/api/jobs/{job_id}").json()["job"]
            if record["state"] in states:
                return record
            if record["state"] == "failed":
                self.fail(record["error"])
            time.sleep(.02)
        self.fail("Local worker did not reach the expected state")

    def test_finder_chart_image_is_drawn_locally_for_the_local_session(self):
        from app.finder_chart_image import FinderChartTargetError, FinderChartUnavailable
        anonymous = TestClient(self.app, base_url="http://127.0.0.1:8765")
        with patch("app.finder_chart_image.finder_chart_png", return_value=b"\x89PNG fixture") as draw:
            self.assertEqual(anonymous.get("/api/finder-chart?planet_name=WASP-12+b").status_code, 401)
            draw.assert_not_called()
            response = self.client.get("/api/finder-chart?planet_name=WASP-12+b&orientation=0,-1,1,0")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.content, b"\x89PNG fixture")
        self.assertEqual(draw.call_args.args, ("WASP-12 b", self.root / "work/finder-charts", "0,-1,1,0"))
        for error, status in ((FinderChartTargetError("Enter the complete planet name."), 422),
                              (FinderChartUnavailable("Sky survey image unavailable. Try again."), 502)):
            with patch("app.finder_chart_image.finder_chart_png", side_effect=error):
                response = self.client.get("/api/finder-chart?planet_name=WASP-12+b")
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.json()["error"], str(error))
        anonymous.close()

    def test_nextfinder_link_opens_the_verified_field(self):
        from urllib.parse import parse_qsl, urlsplit
        from local_runner.finder_chart import finder_chart
        identity = {"ra": 31.0427614, "dec": 46.6878512, "planet_name": "HAT-P-32 b", "host_name": "HAT-P-32"}
        with patch("app.catalog_targets.resolve_planet_coordinates", return_value=identity):
            response = finder_chart("HATP-32 b", "nextfinder")
        self.assertEqual(response.status_code, 303)
        location = urlsplit(response.headers["location"])
        self.assertEqual(f"{location.scheme}://{location.netloc}{location.path}", "https://arbiter.nextastro.org/toolkit/star-chart")
        self.assertEqual(dict(parse_qsl(location.query)), {"target": "HAT-P-32", "fov": "0.940667", "mag": "15",
            "ra": "31.042761", "dec": "46.687851", "target_ra": "31.042761", "target_dec": "46.687851"})

    def test_loopback_session_origin_and_owner_boundaries(self):
        anonymous = TestClient(self.app, base_url="http://127.0.0.1:8765")
        self.assertEqual(anonymous.get("/api/local/account").status_code, 401)
        self.assertEqual(self.client.get("http://attacker.test/").status_code, 403)
        self.assertEqual(self.client.post("/api/local/connect", headers={"Origin": "https://attacker.test"}).status_code, 403)
        self.assertNotIn("token", self.client.get("/api/local/account").json())
        job_id, _ = self.upload()
        self.cloud.connection["user"] = {"id": str(uuid4()), "observerCode": "OTHER"}
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}/frames/0").status_code, 404)
        self.assertEqual(self.client.get("/api/jobs").json()["jobs"], [])
        anonymous.close()

    def test_inspection_previews_exclusions_manual_stars_and_preparation_are_local(self):
        job_id, original = self.upload(frames=6)
        response = self.client.get(f"/api/jobs/{job_id}/review")
        self.assertEqual(response.status_code, 200, response.text)
        review = response.json()
        self.assertEqual(len(review["frames"]), 6)
        self.assertNotIn("target", review, "Inspection must not choose stars")
        preview = self.client.get(f"/api/jobs/{job_id}/frames/0?resolution=preview")
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["pixels"]["dtype"], "float32-le")
        excluded = review["frames"][-1]["path"]
        self.assertEqual(self.client.patch(f"/api/jobs/{job_id}/review", json={"revision": review["revision"], "excluded_frames": [excluded]}).status_code, 200)
        selection = {"reference_frame": review["frames"][0]["path"], "target": [63, 48], "comparisons": [[20, 35]],
                     "excluded_frames": [excluded], "planet_name": "CoRoT-2 b", "pixel_binning": "2x2", "filter_name": "MObs CV",
                     "latitude": 31.675467, "longitude": -110.951376, "elevation": 1268}
        def reduce(request, progress, cancelled):
            metadata = inspect_observation(request, build_initialization=True, cancelled=cancelled)
            root = self.root / "work" / job_id
            (root / "output/AAVSO_CoRoT2.txt").write_text(report_text(EXOPLANET_NAME="CoRoT-2 b"))
            Image.new("RGB", (30, 20)).save(root / "output/FinalLightCurve_CoRoT2.png")
            return ReductionResult(metadata=metadata, artifacts=_artifacts(root), quality=QualityMetrics(
                radius_ratio=.12, radius_ratio_uncertainty=.02, residual_scatter_percent=1.09,
                transit_depth_percent=1.44, transit_depth_uncertainty_percent=.48, comparison_star="#2"))
        with patch.object(self.worker, "run_reduction", side_effect=reduce), patch("app.main.standard_filters", return_value=["MObs CV"]):
            started = self.client.post(f"/api/jobs/{job_id}/run", json={"selection": selection})
            self.assertEqual(started.status_code, 200, started.text)
            record = self.wait_for(job_id, {"succeeded"})
        self.assertEqual(record["frameCount"], 5)
        self.assertEqual(record["quality"], {
            "radiusRatio": .12, "radiusRatioUncertainty": .02, "residualScatterPercent": 1.09,
            "transitDepthPercent": 1.44, "transitDepthUncertaintyPercent": .48, "comparisonStar": "#2", "transitOutsideFrames": False})
        audit = json.loads((self.root / "work" / job_id / "reduction-selection.json").read_text())
        self.assertEqual(audit["target"], [63, 48])
        self.assertEqual(audit["comparisons"], [[20, 35]])
        self.assertEqual(len(audit["staged_frames"]), 5)
        self.assertEqual((self.root / "data" / job_id / "input.zip").read_bytes(), original)
        report = next(item for item in record["artifacts"] if item["kind"] == "report")
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}/artifacts/{report['path']}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}/artifacts/dataset/private.fits").status_code, 404)

    def test_sync_registers_attempt_before_progress_and_retains_results_when_offline(self):
        job_id, _ = self.upload()
        calls = []
        def request(method, path, **kwargs):
            calls.append((method, path, kwargs))
            if path == "/api/local/pair":
                return {"connected": True, "user": self.cloud.user}
            return {"accepted": True}
        with patch.object(self.cloud, "request", side_effect=request):
            self.cloud.sync_once(self.store)
        manifest = self.cloud.manifest(job_id)
        paths = [path for _, path, _ in calls]
        self.assertLess(paths.index("/api/local/jobs"), paths.index(f"/api/local/jobs/{job_id}/status"))
        self.assertEqual(manifest["registered_attempt"], manifest["attempt"])
        self.assertTrue(all("pixels" not in json.dumps(kwargs) for _, _, kwargs in calls))
        with patch.object(self.cloud, "request", side_effect=CloudError("Offline")):
            self.cloud.sync_once(self.store)
        self.assertEqual(self.cloud.error, "Offline")
        self.assertEqual(self.client.get(f"/api/jobs/{job_id}/review").status_code, 200)
        self.assertTrue((self.root / "data" / job_id / "input.zip").is_file())

    def test_bad_data_flags_are_personal_reversible_and_stable_per_observing_dataset(self):
        from local_runner.app import archive_flag_key, archive_is_bad
        run = {"id": "a" * 64, "target": "WASP-52", "night": "2026-07-21", "telescope": "Cecilia",
               "site": "AZ", "camera": "Main", "exposure": 60, "filter": "Clear", "frames": 30}
        listing = {"runs": [run]}
        with patch.object(self.worker.microobservatory, "listing", return_value=listing):
            response = self.client.put("/api/microobservatory/flags", json={"runId": run["id"], "bad": True})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["bad"])
            changed = {**run, "id": "b" * 64, "frames": 300}
            self.assertEqual(archive_flag_key(changed), archive_flag_key(run))
            flags = json.loads((self.cloud.root / "archive-flags.json").read_text())
            self.assertTrue(archive_is_bad(flags, self.cloud.user["id"], changed))
            self.assertFalse(archive_is_bad(flags, "another-account", changed))
            self.assertFalse(archive_is_bad(flags, self.cloud.user["id"], {**changed, "night": "2026-07-22"}))
            with patch.object(self.worker.microobservatory, "select", return_value=run):
                blocked = self.client.post("/api/microobservatory", json={"runId": run["id"], "confirmImport": True})
                self.assertEqual(blocked.status_code, 409)
                self.assertTrue(blocked.json()["badData"])
            self.assertFalse(self.client.put("/api/microobservatory/flags", json={"runId": run["id"], "bad": False}).json()["bad"])
        lco = {**run, "provider": "lco", "dataset_scope": "123"}
        self.assertNotEqual(archive_flag_key(lco), archive_flag_key({**lco, "dataset_scope": "124"}))

    def test_lco_browses_with_a_connected_account_and_no_private_unlock(self):
        from app.lco_recent import recent_targets
        with patch.object(self.cloud, "request", side_effect=AssertionError("LCO must not check the private workspace")) as request, \
             patch.object(self.worker.lco, "listing", return_value={"runs": []}) as listing, \
             patch.object(recent_targets, "listing", return_value={"targets": []}) as recent:
            self.assertEqual(self.client.get("/api/lco?target=CoRoT-2").status_code, 200)
            listing.assert_called_once()
            self.assertEqual(self.client.get("/api/lco/recent").json(), {"targets": []})
            recent.assert_called_once()
            request.assert_not_called()

    def test_private_access_grants_stay_out_of_local_state_and_responses(self):
        def request(method, path, **kwargs):
            self.assertEqual(path, "/api/local/access")
            if method == "POST":
                if kwargs["json"]["password"] != "test-only-password":
                    raise CloudError("Incorrect password.", 403)
                return {"unlocked": True, "token": "test-only-private-grant"}
            return {"signed_in": True, "unlocked": kwargs["headers"]["x-private-workspace-token"] == "test-only-private-grant"}
        with patch.object(self.cloud, "request", side_effect=request):
            self.assertFalse(self.client.get("/api/discovery/access").json()["unlocked"])
            self.assertEqual(self.client.post("/api/discovery/access", json={"password": "incorrect"}).status_code, 403)
            unlocked = self.client.post("/api/discovery/access", json={"password": "test-only-password"})
            self.assertEqual(unlocked.status_code, 200, unlocked.text)
            self.assertNotIn("token", unlocked.json())
            self.assertNotIn("test-only-password", self.cloud.path.read_text())
            self.assertNotIn("private_access_token", self.client.get("/api/local/account").json())
            self.assertTrue(self.client.get("/api/discovery/access").json()["unlocked"])
            with patch.object(self.cloud, "request", side_effect=CloudError("Offline")):
                self.assertEqual(self.client.delete("/api/discovery/access").status_code, 200)
            self.assertNotIn("private_access_token", self.cloud.connection)
            self.assertFalse(self.client.get("/api/discovery/access").json()["unlocked"])

    def test_complete_bundle_is_retained_and_retried_after_a_lost_upload_response(self):
        from app.local_results import validate_bundle
        job_id, _ = self.upload()
        root = self.root / "work" / job_id
        (root / "output").mkdir(exist_ok=True)
        (root / "output/AAVSO_CoRoT2.txt").write_text(report_text(EXOPLANET_NAME="CoRoT-2 b"))
        Image.new("RGB", (30, 20)).save(root / "output/FinalLightCurve_CoRoT2.png")
        self.store.update(job_id, state=JobState.SUCCEEDED, progress=100, message="Done", target="CoRoT-2 b",
                          telescope="Cecilia", observed_at="2019-08-23", frame_count=3)
        uploads = []
        def request(method, path, **kwargs):
            if path == "/api/local/pair":
                return {"connected": True, "user": self.cloud.user}
            if path.endswith("/results"):
                content = kwargs["content"].read()
                uploads.append(content)
                package = self.root / "received.zip"
                package.write_bytes(content)
                with tempfile.TemporaryDirectory() as staging:
                    validate_bundle(package, Path(staging), job_id=job_id, attempt=self.cloud.manifest(job_id)["attempt"],
                                    source_sha256=self.cloud.manifest(job_id)["checksum_sha256"], observer_code="TEST")
                if len(uploads) == 1:
                    raise CloudError("Upload acknowledgement lost")
            return {"accepted": True}
        with patch.object(self.cloud, "request", side_effect=request):
            self.cloud.sync_once(self.store)
            self.assertFalse(self.cloud.manifest(job_id)["synced"])
            self.assertIn("acknowledgement lost", self.cloud.manifest(job_id)["sync_error"])
            self.cloud.sync_once(self.store, force=True)
            self.assertTrue(self.cloud.manifest(job_id)["synced"])
            self.cloud.sync_once(self.store)
        self.assertEqual(len(uploads), 2)
        self.assertEqual(uploads[0], uploads[1])
        self.assertTrue((root / "output/AAVSO_CoRoT2.txt").is_file())


if __name__ == "__main__":
    unittest.main()
