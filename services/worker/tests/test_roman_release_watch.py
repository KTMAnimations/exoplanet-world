"""The operator's watch must pin real pointings and reuse immutable ledgers."""

import datetime as dt
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.roman import acquisition, release_watch
from app.roman.benchmark import demo_curve
from app.roman.config import parse, utc_time
from app.roman.files import read
from app.roman.pipeline import execute
from app.roman.workspace import Conflict, Workspace
from test_roman_workspace import ARCHIVE, product


def page(*ids):
    return dict(
        totalResults=len(ids),
        results=[dict(program=1420, detector=id, optical_element="F146") for id in ids],
    )


class ReleaseWatch(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.ws = Workspace(Path(scratch.name) / ".roman" / str(uuid4()), hosted=True)

    def test_provision_is_independent_and_idempotent(self):
        root = self.ws.root.parents[1]
        config = release_watch.provision(root)
        self.assertEqual(set(config), {"owner", "image", "catalog"})
        self.assertNotEqual(config["owner"], self.ws.root.name)
        self.assertEqual(self.ws.list_runs(), [])
        self.assertEqual(config, release_watch.provision(root))
        registered = Workspace(root / ".roman" / config["owner"], hosted=True)
        self.assertEqual(
            {r["id"] for r in registered.list_runs()},
            {config["image"], config["catalog"]},
        )

    def test_enrollment_is_bounded_and_not_an_http_setting(self):
        image, catalog = [
            release_watch.enroll(self.ws, k) for k in ("image", "catalog")
        ]
        self.assertNotEqual(image["id"], catalog["id"])
        self.assertEqual(
            self.ws.detail(image["id"])["config"]["ramp_policy"], "recovered"
        )
        self.assertEqual(self.ws.detail(catalog["id"])["config"]["search"], "both")
        with self.assertRaises(Conflict):
            self.ws.create(dict(ARCHIVE, watch=True))
        self.ws.action(image["id"], "pause")
        self.assertEqual(release_watch.enroll(self.ws, "image")["state"], "paused")
        self.assertEqual(len(self.ws.list_runs()), 2)
        for key in ("watch_seconds", "release_product", "recipient", "_release"):
            with self.assertRaises(ValueError):
                parse(dict(ARCHIVE, watch=True, **{key: True}), None, hosted=True)
        with self.assertRaises(ValueError):
            self.ws.create({"mode": "demo"}, _release=True)

    def test_malformed_survey_page_is_not_accepted_as_empty(self):
        with patch.object(
            release_watch.mast_http,
            "query",
            side_effect=[
                page("WFI99"),
                {"totalResults": 20, "results": []},
                page("WFI07", "WFI06"),
            ],
        ):
            for _ in range(2):
                with self.assertRaises(release_watch.mast_http.ArchiveError):
                    release_watch.detectors(None, None)
            self.assertEqual(
                release_watch.detectors(None, None), (["WFI06", "WFI07"], 2)
            )

    def test_empty_then_release_then_revised_and_stopped(self):
        ws = self.ws
        run = release_watch.enroll(ws, "catalog")["id"]
        first = product()
        second = product(2)
        other = replace(product(3), ra=270)
        changed = replace(second, crds_context="updated")
        with (
            patch.object(
                release_watch.mast_http, "query", side_effect=[page(), page("WFI06")]
            ) as query,
            patch.object(
                acquisition.archive,
                "discover",
                side_effect=[
                    [first, second, other],
                    [first, second],
                    [first, second],
                    [first, changed],
                ],
            ) as discovery,
            patch.object(
                acquisition,
                "curves",
                side_effect=[[demo_curve(days=21.0)], [demo_curve(days=21.0)]],
            ) as measure,
        ):
            waiting = execute(ws, run)
            self.assertEqual(waiting["state"], "waiting")
            self.assertEqual(waiting["revision"], 0)
            self.assertEqual(
                ws.detail(run)["last_archive_check"],
                read(ws.path(run) / "poll.json")["checked_utc"],
            )
            self.assertLess(
                abs(
                    (
                        utc_time(waiting["next_check"])
                        - utc_time(waiting["updated_at"])
                    ).total_seconds()
                    - 60
                ),
                2,
            )
            self.assertEqual(
                read(ws.path(run) / "poll.json")["audit"]["total_datasets"], 0
            )
            for rev in (1, 1, 2):
                ws.action(run, "refresh")
                done = execute(ws, run)
                self.assertEqual(done["revision"], rev, done)
                self.assertEqual(done["state"], "waiting")
            self.assertEqual(query.call_count, 2)
            self.assertEqual(measure.call_count, 2)
            self.assertEqual(discovery.call_args_list[0].kwargs["target"], None)
            for call in discovery.call_args_list[1:]:
                self.assertEqual(call.kwargs["target"], (269.0, -29.0))
                self.assertTrue(call.kwargs["newest"])
            self.assertEqual(ws.detail(run)["config"]["ra_deg"], 269.0)
            self.assertEqual(
                ws.detail(run, revision=1)["results"][0]["kind"], "transit"
            )
            self.assertIsNone(ws.action(run, "stop_watch")["next_check"])

    def test_product_not_yet_available_rotates_then_retries(self):
        run = release_watch.enroll(self.ws, "image")["id"]
        with (
            patch.object(
                release_watch.mast_http, "query", return_value=page("WFI01", "WFI02")
            ),
            patch.object(
                acquisition.archive, "discover", side_effect=[[], []]
            ) as discover,
        ):
            for i in range(2):
                if i:
                    self.ws.action(run, "refresh")
                self.assertEqual(execute(self.ws, run)["revision"], 0)
            self.assertEqual(
                [k.kwargs["detector"] for k in discover.call_args_list],
                ["WFI01", "WFI02"],
            )
            self.assertNotIn("ra_deg", self.ws.detail(run)["config"])

    def test_review_order_retains_all_signals(self):
        rows = [
            {"disposition": "check_field", "kind": "transit", "event_count": 7},
            {"disposition": "review", "kind": "transit", "event_count": 3},
            {"disposition": "anomaly", "kind": "microlensing"},
            {"disposition": "rising", "kind": "microlensing"},
            {"disposition": "review", "kind": "short_lens"},
            {"disposition": "review", "kind": "single_dip"},
        ]
        self.assertEqual(
            sorted(rows, key=release_watch.review_order),
            [rows[i] for i in [2, 3, 1, 4, 0, 5]],
        )

    def test_existing_watches_stay_hourly(self):
        run = self.ws.create(dict(ARCHIVE, watch=True))["id"]
        with patch.object(acquisition.archive, "discover", return_value=[]):
            st = execute(self.ws, run)
        self.assertLess(
            abs(
                (
                    utc_time(st["next_check"])
                    - utc_time(st["updated_at"])
                    - dt.timedelta(hours=1)
                ).total_seconds()
            ),
            2,
        )
