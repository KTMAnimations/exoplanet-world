"""Worker boundary, queue recovery and live process smoke test with temporary storage."""

from __future__ import annotations

import io
import json
import tempfile
import time
from threading import Event
import numpy as np
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.roman import service
from app.roman.api import router
from app.roman.files import read, save
from app.roman.pipeline import execute
from app.roman.workspace import Workspace
from app.roman.archive import ArchiveError
from app.roman.inventory import summarize_products
from app.roman import acquisition
from app.roman.models import LightCurve, Source
from test_roman_workspace import product


def authorize(authorization: str | None = Header(default=None)):
    if authorization != "Bearer test":
        raise HTTPException(401, "Authentication required.")


class RomanApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.assert_open = True

        def require_open():
            if not self.assert_open:
                raise HTTPException(409, "Wait for the update.")

        app = FastAPI()
        app.include_router(router(lambda: self.root, authorize, require_open))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.owner = str(uuid4())
        self.prefix = f"/roman/{self.owner}"
        self.other = f"/roman/{uuid4()}"
        self.client.headers["Authorization"] = "Bearer test"
        self.ws = Workspace(self.root / ".roman" / self.owner, hosted=True)
        self.storage = patch("app.storage.require_space")
        self.storage.start()
        self.addCleanup(self.storage.stop)

    def test_watch_lookup_is_private_and_never_enrolls(self):
        from app.roman.release_watch import provision

        route = "/roman-watch"
        marker = self.root / ".roman" / ".release-1420.json"
        self.assertEqual(self.client.get(route).status_code, 404)
        self.assertFalse(marker.exists())
        settings = provision(self.root)
        self.assertEqual(
            self.client.get(route, headers={"Authorization": "bad"}).status_code, 401
        )
        self.assertEqual(self.client.post(route).status_code, 405)
        with patch.dict("os.environ", EXOPLANET_WORLD_LOCAL_HELPER="1"):
            self.assertEqual(self.client.get(route).status_code, 404)
        ws = Workspace(self.root / ".roman" / settings["owner"], hosted=True)
        ws.action(settings["image"], "pause")
        self.assertEqual(
            self.client.get(route + "?owner=" + self.owner).json(), settings
        )
        self.assertEqual(ws.get(settings["image"])["state"], "paused")
        self.assertEqual(self.ws.list_runs(), [])

    def test_inventory_costs_and_coverage_without_download_or_search(self):
        path = self.prefix + "/inventory"
        body = {"mode": "commissioning"}
        with (
            patch.object(acquisition.archive, "download") as transfer,
            patch.object(
                acquisition,
                "discover_products",
                return_value=(
                    [replace(product(), ra=359.999), replace(product(2), ra=0.001)],
                    {"missing_products": ["p"], "truncated": True},
                ),
            ) as discover,
        ):
            self.assertEqual(
                self.client.post(
                    path, json=body, headers={"Authorization": "bad"}
                ).status_code,
                401,
            )
            for payload in (
                {"mode": "demo"},
                {**body, "sources_csv": "a"},
                {**body, "max_exposures": 8000},
            ):
                self.assertEqual(self.client.post(path, json=payload).status_code, 400)
            discover.assert_not_called()
            response = self.client.post(path, json=body)
            self.assertEqual(response.status_code, 200)
            values = response.json()
            self.assertEqual(discover.call_args.args[0]["max_sources"], 1000)
            self.assertEqual(
                (values["bytes"], values["exposures"], values["visits"]), (40, 2, 1)
            )
            self.assertAlmostEqual(values["median_spacing_s"], 60)
            self.assertLess(values["max_offset_deg"], 0.003)
            self.assertEqual(values["missing"], 1)
            self.assertEqual(len(values["warnings"]), 2)
            discover.return_value = ([], {})
            self.assertIsNone(self.client.post(path, json=body).json()["span_hours"])
            discover.side_effect = ArchiveError("private upstream diagnostic")
            failed = self.client.post(path, json=body)
            self.assertEqual(failed.status_code, 503)
            self.assertNotIn("private", failed.text)
            self.assertEqual(self.ws.list_runs(), [])
            transfer.assert_not_called()
        distant = summarize_products([product(), replace(product(2), dec=-28.8)], {})
        self.assertAlmostEqual(distant["max_offset_deg"], 0.2)
        self.assertIn("sky position", distant["warnings"][0])
        self.assertEqual(len(distant["pointings"]), 2)

    def test_inventory_identifies_intentional_subset_without_echoing_private_notes(
        self,
    ):
        test = {"method": "explicit_dataset_exclusion", "reason": "private selection"}
        selected = summarize_products([product()], {"sensitivity": test})
        self.assertIn("omits selected exposures", selected["warnings"][0])
        self.assertIn("cannot independently confirm", selected["warnings"][0])
        self.assertNotIn("private selection", str(selected))
        self.assertFalse(selected["truncated"])
        for meta in (None, True, [], {}, {"method": "other"}):
            self.assertEqual(
                summarize_products([product()], {"sensitivity": meta})["warnings"],
                [],
            )

    def test_inventory_resolves_mixed_fields_without_averaging_across_ra_wrap(self):
        items = [
            replace(product(i + 1), ra=ra, dec=0)
            for i, ra in enumerate([359.99, 1, 0.001, 1.01, 0.02])
        ]
        summary = summarize_products(items, {})
        a, b = summary["pointings"]
        self.assertEqual((a["exposures"], b["exposures"]), (3, 2))
        self.assertAlmostEqual(a["ra_deg"], 0.001)
        self.assertEqual(a["median_spacing_s"], 120)
        self.assertEqual(a["bytes"] + b["bytes"], summary["bytes"])
        self.assertEqual(
            summary["pointings"], summarize_products(items[::-1], {})["pointings"]
        )
        self.assertEqual(summarize_products(items, {"target": [0, 0]})["pointings"], [])
        polar = [replace(p, dec=89.99, ra=i * 50) for i, p in enumerate(items)]
        self.assertEqual(len(summarize_products(polar, {})["pointings"]), 1)
        many = [replace(product(i + 1), ra=i) for i in range(33)]
        capped = summarize_products(many, {})
        self.assertEqual(len(capped["pointings"]), 24)
        self.assertEqual(capped["ungrouped"], 9)
        self.assertEqual(capped["exposures"], 33)

    def test_long_inventory_uses_owner_lease_and_never_enqueues_a_run(self):
        path = self.prefix + "/inventory"
        payload = {"mode": "commissioning", "background": True}
        ready = Event()
        release = Event()

        def blocked(cfg, *, progress, cancel):
            progress("Checking detector positions.")
            ready.set()
            release.wait(timeout=12)
            cancel()
            return [product()], {"checked_utc": "2026-12-01T12:00:00Z"}

        with patch.object(
            acquisition, "discover_products", side_effect=blocked
        ) as discover:
            with self.assertRaises(FileNotFoundError):
                read(self.ws.root / ".inventory.json")
            for bad in (
                {**payload, "sources_csv": "unsafe"},
                {**payload, "mode": "demo"},
            ):
                self.assertEqual(self.client.post(path, json=bad).status_code, 400)
            response = self.client.post(path, json=payload)
            self.assertEqual(response.status_code, 202)
            poll = {"request_id": response.json()["request_id"]}
            self.assertTrue(ready.wait(5))
            try:
                self.assertEqual(
                    self.client.post(self.other + "/inventory", json=poll).status_code,
                    404,
                )
                self.assertEqual(
                    self.client.post(path, json={"request_id": 1}).status_code, 400
                )
                self.assertEqual(
                    self.client.post(path, json={**poll, "cancel": 1}).status_code, 400
                )
                self.assertEqual(
                    self.client.post(path, json=poll).json()["message"],
                    "Checking detector positions.",
                )
                self.assertEqual(
                    self.client.post(path, json=payload).json()["request_id"],
                    poll["request_id"],
                )
                self.assertEqual(
                    self.client.post(
                        path, json={**payload, "max_exposures": 8}
                    ).status_code,
                    409,
                )
                self.assertEqual(discover.call_count, 1)
            finally:
                release.set()
            for _ in range(100):
                result = self.client.post(path, json=poll)
                if result.status_code != 202:
                    break
                time.sleep(0.02)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["exposures"], 1)
            self.assertNotIn("signature", result.json())
            self.assertEqual(self.ws.list_runs(), [])

    def test_stopping_inventory_disallows_late_updates_and_expired_polling(self):
        from app.roman.inventory_jobs import preview
        from threading import BoundedSemaphore

        slots = BoundedSemaphore(1)
        started, proceed = Event(), Event()
        body = {"mode": "commissioning", "background": True}

        def wait(cfg, *, progress, cancel):
            started.set()
            proceed.wait(8)
            progress("Late update")
            return [product()], {}

        with patch.object(acquisition, "discover_products", side_effect=wait):
            run = preview(self.ws, body, slots)
            self.assertTrue(started.wait(5))
            poll = {"request_id": run["request_id"]}
            stopped = preview(self.ws, {**poll, "cancel": True}, slots)
            proceed.set()
            self.assertTrue(slots.acquire(timeout=5))
            slots.release()
            self.assertEqual(stopped["status"], "cancelled")
            self.assertEqual(stopped, preview(self.ws, poll, slots))

        with patch.object(
            acquisition,
            "discover_products",
            side_effect=ArchiveError("upstream details"),
        ):
            new = preview(self.ws, body, slots)
            self.assertTrue(slots.acquire(timeout=5))
            slots.release()
            self.assertNotEqual(new["request_id"], run["request_id"])
            with self.assertRaises(FileNotFoundError):
                preview(self.ws, poll, slots)
            report = preview(self.ws, {"request_id": new["request_id"]}, slots)
            self.assertEqual(report["status"], "failed")
            self.assertNotIn("upstream details", report["message"])
        path = self.ws.root / ".inventory.json"
        data = read(path)
        for key in ("updated", "started", "last_poll"):
            save(path, {**data, "status": "running", key: 0.0})
            expired = preview(self.ws, {"request_id": new["request_id"]}, slots)
            self.assertEqual(expired["status"], "failed")
            self.assertIn("expired", expired["message"])

    def test_sky_lookup_and_targeted_run_preserve_original_source(self):
        old, unseen = product(), product(2)
        visit = "0142002002001002003"
        observed = [old.dataset, unseen.dataset, f"r{visit}_0001_wfi06_f146"]
        catalog = [old]
        curve = LightCurve(
            Source("00012", 269.0, -29.0, {"radius_solar": 0.9}),
            2461303.0 + np.arange(14) / 100,
            np.ones(14),
            np.full(14, 0.001),
            np.repeat("F146", 14),
            np.full(14, 66.0),
            np.zeros(14, np.uint32),
            "BJD_TDB",
        )
        run = self.ws.create(
            {"mode": "archive", "program": 1420, "visits": [old.visit_id]}
        )["id"]
        with (
            patch.object(acquisition.archive, "discover", return_value=catalog),
            patch.object(acquisition, "curves", return_value=[curve]),
        ):
            self.assertEqual(execute(self.ws, run)["state"], "complete")
        rid = self.ws.detail(run, filter="all")["results"][0]["id"]
        origin = {"run_id": run, "result_id": rid}
        path = self.prefix + "/inventory"
        body = {
            "background": True,
            "sky_origin": origin,
            "end_utc": "2027-02-16T00:00:00Z",
        }
        with (
            patch(
                "app.roman.sky_history.sky_history",
                return_value={
                    "groups": [{"datasets": observed, "visits": [old.visit_id, visit]}]
                },
            ) as query,
            patch.object(acquisition.archive, "download") as transfer,
        ):
            for invalid in [
                {"sky_origin": {"run_id": []}},
                {"start_utc": "2027-04-20T00:00:00Z"},
                {"end_utc": 0},
                {"ra_deg": 0.0},
                {"sources_csv": "foo"},
            ]:
                self.assertEqual(
                    self.client.post(path, json={**body, **invalid}).status_code, 400
                )
            self.assertEqual(
                self.client.post(self.other + "/inventory", json=body).status_code, 404
            )
            query.assert_not_called()
            request = self.client.post(path, json=body)
            self.assertEqual(request.status_code, 202)
            poll = {"request_id": request.json()["request_id"]}
            for _ in range(100):
                response = self.client.post(path, json=poll)
                if response.status_code != 202:
                    break
                time.sleep(0.01)
            self.assertEqual(response.status_code, 200)
            group = response.json()["groups"][0]
            self.assertEqual(group["in_original"], 1)
            self.assertEqual(group["additional_visits"], [old.visit_id, visit])
            self.assertEqual(group["additional_datasets"], observed[1:])
            self.assertEqual(query.call_args.args, (269.0, -29.0))
            self.assertEqual(query.call_args.kwargs["end_utc"], body["end_utc"])
            transfer.assert_not_called()
            self.assertEqual(len(self.ws.list_runs()), 1)

        selection = {
            "program": 1420,
            "visits": [old.visit_id],
            "datasets": [old.dataset],
            "detector": "WFI06",
            "band": "F146",
            "product": "catalog",
            "max_exposures": 35,
        }
        request = {"target_origin": origin, "selection": selection}
        self.assertEqual(self.client.post(self.other, json=request).status_code, 404)
        for invalid in [
            {"watch": True},
            {"sources_csv": "untrusted"},
            {"visits": []},
            {"datasets": []},
            {"datasets": [observed[-1]]},
            {"datasets": [old.dataset, old.dataset]},
            {"ra_deg": 0.0},
            {"max_exposures": 2001},
            {"program": 1},
            {"ramp_policy": "uniform"},
        ]:
            self.assertEqual(
                self.client.post(
                    self.prefix, json={**request, "selection": {**selection, **invalid}}
                ).status_code,
                400,
            )
        target = self.client.post(self.prefix, json=request)
        self.assertEqual(target.status_code, 202)
        child = target.json()["id"]
        self.assertEqual(
            read(self.ws.path(child) / "roster.json")[0]["metadata"]["radius_solar"],
            0.9,
        )
        with (
            patch.object(
                acquisition.archive, "discover", return_value=catalog
            ) as discover,
            patch.object(acquisition, "curves", return_value=[curve]),
        ):
            self.assertEqual(execute(self.ws, child)["state"], "complete")
            self.assertEqual(discover.call_args.kwargs["target"], (269.0, -29.0))
            self.assertEqual(discover.call_args.kwargs["datasets"], [old.dataset])
        details = self.ws.detail(child, filter="all")
        self.assertEqual(details["target_origin"], origin)
        self.assertEqual(details["config"]["max_sources"], 1)
        self.assertFalse(details["watch"])
        self.assertEqual(self.ws.result(child, rid)["target_origin"], origin)
        with zipfile.ZipFile(io.BytesIO(self.ws.export(child))) as archive:
            self.assertEqual(json.loads(archive.read("target-origin.json")), origin)
        with zipfile.ZipFile(io.BytesIO(self.ws.export(child, rid))) as archive:
            self.assertEqual(
                json.loads(archive.read("metadata.json"))["context"]["target_origin"],
                origin,
            )

    def test_refit_removes_only_confirmed_exposures_with_frozen_inputs(self):
        from app.roman.files import file_sha, revision_dir
        from test_roman_ingest_catalog import detector

        # Use real WFI-schema Parquet inputs and actual ensemble photometry.
        coords = np.arange(96) * 0.001 + 10
        pairs = [
            detector(
                self.root,
                i,
                coords,
                warning_flags=(np.arange(96) < (50 if i == 1 else 0)).astype("i4"),
            )
            for i in range(1, 14)
        ]
        products = [p for p, _ in pairs]
        pins = {
            path: dict(
                filename=p.filename,
                revision=p.revision,
                size=p.size,
                sha256=file_sha(path),
            )
            for p, path in pairs
        }
        calls = []

        def fetch(p, _cache, **kwargs):
            path = self.root / p.filename
            calls.append((p.dataset, kwargs.get("expected_sha256")))
            return path

        self.enterContext(
            patch.object(acquisition.archive, "download", side_effect=fetch)
        )
        self.enterContext(
            patch.object(
                acquisition.archive,
                "download_receipt",
                side_effect=lambda p: pins[p].copy(),
            )
        )
        spec = {
            "mode": "archive",
            "program": 1054,
            "search": "lensing",
            "datasets": [p.dataset for p in products],
            "sources_csv": "source_id,ra_deg,dec_deg\n"
            + "".join(f"{i:04},{ra},0\n" for i, ra in enumerate(coords)),
        }
        run = self.ws.create(spec)["id"]
        with patch.object(acquisition.archive, "discover", return_value=products):
            self.assertEqual(execute(self.ws, run)["state"], "complete")
        parent = self.ws.detail(run)
        flagged = parent["coverage"]["exposure_checks"]["flagged_ids"]
        self.assertEqual(flagged, [products[0].dataset])
        original = self.ws.path(run)
        rev = revision_dir(original, 1)
        baseline = [
            file_sha(rev / f) for f in ("manifest.json", "completed.json", "index.json")
        ]
        request = dict(
            action="refit",
            revision=1,
            exclude=flagged,
            max_bytes=parent["inventory"]["bytes"],
        )
        url = f"{self.prefix}/{run}"
        calls.clear()
        self.assertEqual(
            self.client.post(f"{self.other}/{run}", json=request).status_code, 404
        )
        for change in (
            dict(exclude=[products[1].dataset]),
            dict(exclude=[]),
            dict(exclude=flagged * 2),
            dict(revision=True),
            dict(revision=2),
            dict(max_bytes=True),
            dict(max_bytes=1),
            dict(manifest="manifest.json"),
        ):
            with self.subTest(request=change):
                self.assertIn(
                    self.client.post(url, json={**request, **change}).status_code,
                    (400, 409),
                )
        self.assertEqual(len(self.ws.list_runs()), 1)
        start = self.client.post(url, json=request)
        self.assertEqual(start.status_code, 200, start.text)
        child = start.json()["id"]
        self.assertEqual(self.client.post(url, json=request).json()["id"], child)
        self.assertFalse(calls)
        self.assertFalse(start.json()["watch"])
        self.assertEqual(start.json()["field_refit"]["run_id"], run)
        self.assertNotIn("_refit_sha256", start.json())
        with patch.object(
            acquisition.archive,
            "discover",
            side_effect=AssertionError("Unexpected discovery"),
        ):
            result = execute(self.ws, child)
        self.assertEqual(result["state"], "complete", result.get("error"))
        self.assertEqual(result["counts"]["exposures"], 12)
        self.assertEqual(result["counts"]["searched"], len(coords))
        self.assertEqual(
            calls, [(p.dataset, pins[path]["sha256"]) for p, path in pairs[1:]]
        )
        self.assertEqual(
            baseline,
            [
                file_sha(rev / f)
                for f in ("manifest.json", "completed.json", "index.json")
            ],
        )
        self.assertEqual(len(self.ws.list_runs()), 2)
        self.assertEqual(
            self.client.post(
                f"{self.prefix}/{child}", json={"action": "refresh"}
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(f"{self.prefix}/{child}", json=request).status_code, 409
        )
        with zipfile.ZipFile(io.BytesIO(self.ws.export(child))) as z:
            manifest = json.loads(z.read("manifest.json"))
            self.assertEqual(manifest["audit"]["sensitivity"]["excluded_products"], 1)
            self.assertFalse(manifest["audit"]["complete"])
            self.assertEqual(len(manifest["replay"]["roster"]), len(coords))
            self.assertEqual(len(manifest["sha256"]), 12)
        rid = self.ws.detail(child, filter="all")["results"][0]["id"]
        row = self.ws.result(child, rid)
        (link,) = row["field_refit"]["original_results"]
        self.assertEqual(self.ws.result(run, link["id"])["source_id"], row["source_id"])
        self.assertEqual(link["kind"], "no_signal")
        with zipfile.ZipFile(io.BytesIO(self.ws.export(child, rid))) as z:
            self.assertIn("Exposure sensitivity check", z.read("report.md").decode())
            self.assertEqual(
                json.loads(z.read("metadata.json"))["context"]["field_refit"][
                    "excluded"
                ],
                1,
            )

    def test_image_check_retains_parent_and_restricts_exposures(self):
        catalog = [product(n) for n in range(1, 54)]

        def calibrated(p):
            name = p.dataset + "_cal.asdf"
            return replace(
                p, kind="image", filename=name, uri="mast:ROMAN/product/" + name
            )

        images = [calibrated(p) for p in [*catalog, product(54)]]
        n = len(catalog)
        time = np.arange(n) / 5 - (n - 1) / 10
        curve = LightCurve(
            Source("000924", 269.0, -29.0),
            2461303.0 + time / 24,
            1 - 0.03 * (np.abs(time) < 0.85),
            np.full(n, 0.001),
            np.repeat("F146", n),
            np.full(n, 66.0),
            np.zeros(n, np.uint32),
            "BJD_TDB",
            exposure_id=[p.dataset for p in catalog],
        )
        cfg = {
            "mode": "archive",
            "program": 1420,
            "visits": [catalog[0].visit_id],
            "search": "transit",
        }
        run = self.ws.create(cfg)["id"]
        with (
            patch.object(acquisition.archive, "discover", return_value=catalog),
            patch.object(acquisition, "curves", return_value=[curve]),
        ):
            self.assertEqual(execute(self.ws, run)["state"], "complete")
        parent = self.ws.detail(run)
        rid = parent["results"][0]["id"]
        item = f"{self.prefix}/{run}/results/{rid}"
        observational = self.client.get(item).json()
        self.assertTrue(observational["can_check_images"])
        self.assertEqual(parent["inventory"]["exposures"], n)
        payload = {"action": "check_images", "max_exposures": 40}
        for change in (
            {"max_exposures": True},
            {"max_exposures": 101},
            {"ramp_policy": "invalid"},
            {"manifest": "remote"},
            {"local": {}},
        ):
            self.assertEqual(
                self.client.post(item, json={**payload, **change}).status_code, 400
            )
        self.assertEqual(
            self.client.post(
                item.replace(self.prefix, self.other), json=payload
            ).status_code,
            404,
        )
        queued = self.client.post(item, json=payload)
        self.assertEqual(queued.status_code, 202)
        child = queued.json()["image_check"]["run_id"]
        self.assertEqual(
            self.client.post(item, json=payload).json()["image_check"]["run_id"], child
        )
        self.assertEqual(
            self.client.post(
                item, json={**payload, "ramp_policy": "strict"}
            ).status_code,
            409,
        )
        selected = read(self.ws.path(child) / "paired-request.json")["selection"]
        self.assertEqual(len(selected), 40)
        # Check that even a quiet independent image search saves its negative
        # evidence. The frequencies of the blind search are not reused.
        quiet = replace(
            curve.subset(np.isin(curve.exposure_id, selected)),
            flux=np.ones(len(selected)),
        )
        with (
            patch.object(acquisition.archive, "discover", return_value=images),
            patch.object(acquisition, "curves", return_value=[quiet]),
        ):
            outcome = execute(self.ws, child)
            self.assertEqual(outcome["state"], "complete", outcome)
        measured = self.client.get(item).json()
        self.assertEqual(measured["signal"], observational["signal"])
        self.assertEqual(measured["image_check"]["state"], "complete")
        paired = measured["paired_photometry"]
        self.assertEqual(paired["status"], "discrepant")
        self.assertEqual(measured["assessment"]["disposition"], "check_field")
        self.assertEqual(paired["shared_count"], len(selected))
        self.assertGreater(paired["in_count"], 0)
        self.assertGreater(paired["baseline_count"], 0)
        self.assertEqual(self.ws.detail(child)["counts"]["exposures"], len(selected))
        detail = self.ws.result(child, paired["image_result"])
        self.assertEqual(detail["kind"], "no_signal")
        self.assertEqual(detail["paired_photometry"], paired)
        self.assertEqual(
            self.client.post(
                f"{self.prefix}/{child}/results/{paired['image_result']}", json=payload
            ).status_code,
            400,
        )
        new = self.client.post(item, json={**payload, "ramp_policy": "strict"}).json()
        self.assertNotEqual(new["image_check"]["run_id"], child)
        self.assertIsNone(new["paired_photometry"])
        self.assertEqual(
            self.ws.result(child, paired["image_result"])["paired_photometry"], paired
        )
        history = list((self.ws.path(run) / "r000001" / "history" / rid).glob("*.json"))
        self.assertTrue(
            any(read(f).get("paired_photometry") == paired for f in history)
        )

    def test_owner_scope_and_queued_controls(self):
        self.assertEqual(
            self.client.get(self.prefix, headers={"Authorization": "bad"}).status_code,
            401,
        )
        self.assertEqual(self.client.get(self.prefix).json(), {"runs": []})
        self.assertEqual(
            self.client.post(
                self.prefix,
                json={"mode": "demo", "local": {"curves": "/not-permitted"}},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                self.prefix, json={"mode": "archive", "program": 99999}
            ).status_code,
            400,
        )
        run = self.client.post(self.prefix, json={"mode": "demo"})
        self.assertEqual(run.status_code, 202)
        key = run.json()["id"]
        url = f"{self.prefix}/{key}"
        self.assertEqual(self.client.get(f"{self.other}/{key}").status_code, 404)
        self.assertEqual(
            self.client.post(
                f"{self.other}/{key}", json={"action": "cancel"}
            ).status_code,
            404,
        )
        self.assertEqual(self.client.get(f"{self.other}/{key}/export").status_code, 404)
        self.assertEqual(self.client.get(url + "?filter=unknown").status_code, 400)
        self.assertEqual(self.client.get(url + "?revision=0").status_code, 404)
        self.assertEqual(
            self.client.post(url, json={"action": "pause"}).json()["state"], "paused"
        )
        self.assertIsNone(service.work(self.root / ".roman"))
        self.assertEqual(
            self.client.post(url, json={"action": "pause"}).status_code, 409
        )
        self.assertEqual(
            self.client.post(url, json={"action": "cancel"}).json()["state"],
            "cancelled",
        )
        self.assertEqual(
            self.client.post(url, json={"action": "resume"}).json()["state"], "queued"
        )
        self.assertEqual(service.work(self.root / ".roman")[1].name, key)
        self.assert_open = False
        self.assertEqual(
            self.client.post(self.prefix, json={"mode": "demo"}).status_code, 409
        )
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_upload_null_review_exports_and_targeted_actions(self):
        csv = "source_id,time,time_system,band,flux,error,exposure_s,quality\nsample-001,2461488.0,BJD_TDB,F146,1,0.2,66,0\n"
        posted = self.client.post(
            self.prefix, json={"mode": "upload", "light_curve_csv": csv}
        )
        key = posted.json()["id"]
        url = f"{self.prefix}/{key}"
        self.assertEqual(execute(self.ws, key)["state"], "complete")
        all_rows = self.client.get(url + "?filter=all").json()
        self.assertNotIn("light_curve_csv", all_rows["config"])
        self.assertEqual(self.client.get(url).json()["total_results"], 0)
        row = all_rows["results"][0]
        self.assertEqual(row["kind"], "no_signal")
        item = url + "/results/" + row["id"]
        self.assertEqual(
            self.client.get(item.replace(self.prefix, self.other)).status_code, 404
        )
        self.assertEqual(self.client.get(item + "/plot/events").status_code, 400)
        plot = self.client.get(item + "/plot/overview")
        self.assertEqual(plot.headers["content-type"], "image/png")
        self.assertTrue(plot.content.startswith(b"\x89PNG"))
        self.assertIn("no-store", plot.headers["cache-control"])
        self.assertEqual(
            self.client.post(item, json={"action": "fit"}).status_code, 400
        )
        for source in (url, item):
            res = self.client.get(source + "/export")
            self.assertEqual(res.headers["content-type"], "application/zip")
            with zipfile.ZipFile(io.BytesIO(res.content)) as zipped:
                self.assertIsNone(zipped.testzip())
                self.assertFalse(any(".." in k for k in zipped.namelist()))
        self.assertFalse((self.root / "one").exists())

    def test_review_lane_resume_without_rerunning_blind_search(self):
        key = self.ws.create({"mode": "demo"})["id"]
        run = self.ws.path(key)
        service.run_one(run, "")
        data = self.ws.detail(key, filter="transit")
        row = data["results"][0]
        rid = row["id"]
        item = f"{self.prefix}/{key}/results/{rid}"
        self.assertEqual(
            self.client.post(item, json={"action": "catalogs"}).status_code, 400
        )
        self.assertEqual(
            self.client.post(
                item, json={"action": "calibrate", "trials": 50000}
            ).status_code,
            400,
        )
        response = self.client.post(item, json={"action": "calibrate"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["activity"]["state"], "queued")
        self.assertEqual(
            self.client.post(item, json={"action": "calibrate"}).status_code, 409
        )
        self.assertEqual(
            self.client.post(
                item,
                json={
                    "action": "review",
                    "decision": "uncertain",
                    "note": "Pending uncertainty.",
                },
            ).status_code,
            200,
        )
        task = run / "activities" / (rid + ".json")
        save(task, {**read(task), "state": "running"})
        self.assertEqual(
            service.work(self.root / ".roman", priority=True)[1:], (run, rid)
        )
        with patch(
            "app.roman.transit.calibrate_transit",
            return_value={"status": "measured", "trials": 39},
        ) as calibrate:
            service.run_one(run, rid)
            service.run_one(run, rid)
            self.assertEqual(calibrate.call_count, 1)
            self.assertEqual(calibrate.call_args.kwargs["trials"], 39)
        self.assertIsNone(service.work(self.root / ".roman", priority=True))
        complete = self.client.get(item).json()
        self.assertEqual(complete["activity"]["state"], "complete")
        self.assertEqual(complete["calibration"]["trials"], 39)
        self.assertEqual(complete["review"]["decision"], "uncertain")
        self.assertEqual(self.ws.get(key)["revision"], 1)
        self.assertEqual(
            self.client.post(item, json={"action": "calibrate"}).status_code, 202
        )
        service._fail(run, rid, "Worker interrupted.")
        self.assertEqual(self.client.get(item).json()["activity"]["state"], "failed")

    def test_workspace_capacity_only_limits_one_owner(self):
        for _ in range(3):
            self.assertEqual(
                self.client.post(self.prefix, json={"mode": "demo"}).status_code, 202
            )
        self.assertEqual(
            self.client.post(self.prefix, json={"mode": "demo"}).status_code, 409
        )
        self.assertEqual(
            self.client.post(self.other, json={"mode": "demo"}).status_code, 202
        )
        self.assertEqual(len(self.client.get(self.other).json()["runs"]), 1)


if __name__ == "__main__":
    unittest.main()
