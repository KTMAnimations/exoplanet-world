"""Offline regression tests for MAST's multi-level detector file sets."""

from __future__ import annotations

from dataclasses import replace
import json
import unittest
from unittest.mock import MagicMock, patch

import requests

from app.roman import archive
from app.roman.archive import ArchiveError, Product, RevisionChanged, discover


VISIT = "0105402002001002003"
ABSENT = "0105402002001001003"


def row(i=1, visit=VISIT, **values):
    return {
        "program": 1054,
        "visit_id": visit,
        "fileSetName": f"r{visit}_{i:04d}_wfi06_f146",
        "dataset_category": "detector",
        "productLevel": "1, 2, 4",
        "exposure_type": "WFI_IMAGE",
        "detector": "WFI06",
        "optical_element": "F146",
        "access": "PUBLIC",
        "ra": 268.3109478421669,
        "dec": -29.27568934545054,
        "exposure_start_time": f"2026-09-29T20:{i:02d}:59.8370000",
        "exposure_end_time": f"2026-09-29T20:{i + 2:02d}:09.4120000",
        "effective_exposure_time": 66.41188,
        "exposure_time": 68.0,
        "engineering_quality": "OK",
        "exposure_data_problem": "?",
        "exposure_truncated": "F",
        "ephemeris_time": 61312.84305555555,
        "ephemeris_type": "DEFINITIVE",
        "ephemeris_reference_frame": "ICRS/BCRS",
        "spatial_x": 150061102.8,
        "spatial_y": 14147888.9,
        "spatial_z": 5932681.4,
        "velocity_x": -3.5,
        "velocity_y": 27.1,
        "velocity_z": 11.8,
        "filedate": "2026-12-04T14:12:45.3410000",
        "ArchiveFileID": 9007199254740993 + i,
        "calibration_software_version": "1.2.0",
        "crds_context": "roman_0104.pmap",
        **values,
    }


def item(record, catalog=False, **values):
    dataset = record["fileSetName"]
    name = dataset + ("_cat.parquet" if catalog else "_cal.asdf")
    return {
        "dataset": dataset,
        "filename": name,
        "access": "PUBLIC",
        "instrument_name": "WFI",
        "uri": f"{dataset}/{name}",
        "jdaviz_uri": "mast:ROMAN/product/" + name,
        "filters": "" if catalog else "F146",
        "file_suffix": "_cat" if catalog else "_cal",
        "category": "4" if catalog else "2",
        "size": 11755166 if catalog else 225431412,
        "calibration_software_version": "1.2.0",
        "crds_context_used": "" if catalog else "roman_0104.pmap",
        **values,
    }


def response(body=None, status=200, **headers):
    result = requests.Response()
    result.status_code = status
    result.headers.update(headers)
    result._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    result._content_consumed = True
    return result


def search(*rows, count=None):
    return response(
        {"results": list(rows), "totalResults": len(rows) if count is None else count}
    )


def listed(*items):
    return response({"products": list(items)})


class TestArchive(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.client.__enter__.return_value = self.client
        self.enterContext(
            patch.object(archive.mast_http, "session", return_value=self.client)
        )
        self.pause = self.enterContext(patch.object(archive.mast_http, "_pause"))

    def test_invalid_user_fields_do_not_touch_network(self):
        for values in [
            {"program": "01054"},
            {"program": True},
            {"detector": "WFI00"},
            {"band": "GRISM"},
            {"kind": "mosaic"},
            {"visits": [int(VISIT)]},
            {"visits": VISIT},
            {"visits": ["12345" + VISIT[5:]]},
            {"visits": [VISIT + ","]},
            {"datasets": [row()["fileSetName"]], "visits": [ABSENT]},
            {"datasets": []},
            {"datasets": "fake"},
            {"datasets": [None]},
            {"datasets": [row()["fileSetName"]] * 2},
            {"datasets": [row()["fileSetName"] + "_cal.asdf"]},
            {"datasets": [row()["fileSetName"].replace("wfi06", "wfi17")]},
            {"datasets": [row(n)["fileSetName"] for n in range(201)]},
            {"start_utc": "2026-13-01"},
            {"start_utc": "2027-01-01", "end_utc": "2026-01-01"},
            {"target": [360, 0]},
            {"target": [0, float("nan")]},
            {"limit": 0},
            {"limit": True},
            {"limit": 100001},
            {"newest": "false"},
        ]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                discover(**{"program": 1054, **values})
        self.client.post.assert_not_called()

    def test_exact_file_sets_stay_within_partially_measured_visits(self):
        first, second = row(), row(2)
        names = [first["fileSetName"], second["fileSetName"]]
        self.client.post.side_effect = [
            search(second),
            listed(item(second)),
            search(first),
        ]
        audit = {}
        [entry] = discover(1054, datasets=names, audit=audit)
        self.assertEqual(entry.dataset, names[1])
        self.assertEqual(audit["absent_datasets"], names[:1])
        self.assertFalse(audit["complete"])
        self.assertEqual(audit["visits"], [VISIT])
        conditions = self.client.post.call_args_list[0].kwargs["json"]["conditions"]
        self.assertIn({"fileSetName": ",".join(names)}, conditions)
        self.assertFalse(any("visit_id" in row for row in conditions))
        with self.assertRaisesRegex(ArchiveError, "outside"):
            discover(1054, datasets=names[1:])

    def test_discovery_links_catalog_to_detector_exposure_by_dataset(self):
        before = row(1, ABSENT, productLevel="1")
        science = row(2)
        self.client.post.side_effect = [
            search(before, science),
            listed(
                item(science),
                item(science, True),
                item(row(3), True),
                {"filename": "unrelated_ref.asdf"},
            ),
        ]
        audit = {}
        [catalog] = discover(1054, visits=[VISIT, ABSENT], kind="catalog", audit=audit)
        self.assertEqual(catalog.dataset, science["fileSetName"])
        self.assertEqual(catalog.visit_id, VISIT)
        self.assertEqual(catalog.archive_id, "9007199254740995")
        self.assertEqual(catalog.crds_context, "roman_0104.pmap")
        self.assertEqual(catalog.start_utc, "2026-09-29T20:02:59.837000Z")
        self.assertEqual(catalog.exposure_s, 66.41188)
        self.assertEqual(catalog.timing_meta["ephemeris"]["spatial_y"], 14147888.9)
        self.assertEqual(
            catalog.timing_meta["ephemeris"]["time"], science["ephemeris_time"]
        )
        self.assertFalse(catalog.exposure_truncated)
        self.assertTrue(audit["scan_complete"])
        self.assertFalse(audit["complete"])
        self.assertEqual(audit["missing_products"], [before["fileSetName"]])
        self.assertEqual(audit["missing_visits"], [ABSENT])
        self.assertEqual(audit["absent_visits"], [])
        self.assertEqual(audit["bytes"], catalog.size)
        query = self.client.post.call_args_list[0].kwargs["json"]
        self.assertIn({"visit_id": f"{ABSENT},{VISIT}"}, query["conditions"])
        self.assertIn({"dataset_category": "detector"}, query["conditions"])
        self.assertIn({"exposure_type": "WFI_IMAGE"}, query["conditions"])
        self.assertNotIn({"productLevel": "4"}, query["conditions"])

    def test_restricted_missing_and_non_detector_products(self):
        private = row(1, access="RESTRICTED")
        public = row(2)
        raw = row(3, productLevel="1")
        self.client.post.side_effect = [
            search(private, public, raw),
            listed(item(public, access="PRIVATE"), {"filename": "r..._uncal.asdf"}),
        ]
        audit = {}
        self.assertEqual(discover(1054, audit=audit), [])
        self.assertEqual(len(audit["missing_products"]), 3)
        self.assertNotIn(
            private["fileSetName"],
            self.client.post.call_args.kwargs["json"]["dataset_ids"],
        )

    def test_manifest_is_lossless_and_rejects_tampering(self):
        src = row(ephemeris_time=None)
        self.client.post.side_effect = [search(src), listed(item(src))]
        [product] = discover(1054)
        doc = json.loads(json.dumps(product.to_dict()))
        self.assertEqual(product, Product.from_dict(doc))
        self.assertNotIn("ephemeris", product.timing_meta)
        self.assertNotEqual(
            replace(product, crds_context="roman_0105.pmap").revision, product.revision
        )
        for changes in [
            {"filename": "../../x.asdf"},
            {"uri": "file:/x"},
            {"size": 1},
            {"visit_id": int(VISIT)},
            {"url": "https://example.com/"},
            {"dataset": product.dataset.replace("wfi06", "wfi01")},
            {"archive_id": float(9007199254740995)},
            {"revision": "wrong"},
            {"ephemeris": {"bad": 0.0}},
            {"unexpected_field": 1},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                Product.from_dict({**doc, **changes})

    def test_newest_products_reverse_sort_and_page_after_an_unusable_file(self):
        r1, r2, r3, r4 = (row(i) for i in range(1, 5))
        self.client.post.side_effect = [
            search(r4, r3, count=4),
            listed(item(r3)),
            search(r3, r2, r1),
            listed(item(r1), item(r2)),
        ]
        audit = {}
        with patch.object(archive, "_PAGE", 2):
            found = discover(1054, newest=True, limit=2, audit=audit)
        self.assertEqual(
            [p.dataset for p in found], [r2["fileSetName"], r3["fileSetName"]]
        )
        self.assertEqual(audit["scanned_datasets"], 3)
        self.assertEqual(audit["missing_products"], [r4["fileSetName"]])
        self.assertTrue(audit["truncated"])
        requests_sent = [c.kwargs["json"] for c in self.client.post.call_args_list]
        self.assertEqual(requests_sent[0]["sort_desc"], [True, True])
        self.assertEqual(requests_sent[2]["offset"], 0)
        self.assertIn(
            {"exposure_start_time": "<=2026-09-29T20:04:00"},
            requests_sent[2]["conditions"],
        )
        self.assertEqual(audit["overlap_datasets"], 1)
        self.assertEqual(audit["search_pages"], 2)

    def test_new_release_does_not_shift_the_newest_page_boundary(self):
        # A newer item (r5) was added after page 1. An offset search would
        # return r3 again. The UTC seek excludes r5 until the next poll.
        r1, r2, r3, r4, r5 = (row(i, ang_sep=0) for i in range(1, 6))
        self.client.post.side_effect = [
            search(r4, r3, count=4),
            listed(item(r4), item(r3)),
            search(r3, r2, r1),
            listed(item(r2), item(r1)),
            search(r5, count=5),
            listed(item(r5)),
        ]
        audit = {}
        with patch.object(archive, "_PAGE", 2):
            results = discover(
                1054,
                newest=True,
                start_utc="2026-09-29T20:00:00Z",
                end_utc="2026-09-29T21:00:00Z",
                visits=[VISIT],
                target=(268.3, -29.27),
                audit=audit,
            )
        self.assertEqual(
            [p.dataset for p in results], [r["fileSetName"] for r in (r1, r2, r3, r4)]
        )
        self.assertTrue(audit["complete"])
        query = self.client.post.call_args_list[2].kwargs["json"]
        times = [
            entry["exposure_start_time"]
            for entry in query["conditions"]
            if "exposure_start_time" in entry
        ]
        self.assertEqual(times, ["2026-09-29T20:00:00..2026-09-29T20:04:00"])
        self.assertIn({"visit_id": VISIT}, query["conditions"])
        self.assertIn("target", query)
        self.assertEqual(
            discover(1054, newest=True, limit=1)[0].dataset, r5["fileSetName"]
        )

    def test_same_second_overlap_and_growing_unscanned_tail(self):
        r1 = row(1, exposure_start_time="2026-09-29T20:02:59.8370000")
        r2, r3, r4 = (row(i) for i in range(2, 5))
        self.client.post.side_effect = [
            search(r1, r2, count=3),
            listed(item(r1), item(r2)),
            search(r1, r2, r3, r4),
            listed(item(r3), item(r4)),
        ]
        audit = {}
        with patch.object(archive, "_PAGE", 2):
            products = discover(1054, audit=audit, end_utc="2026-09-29T22:00:00Z")
        self.assertEqual(len(products), 4)
        self.assertEqual(audit["initial_total_datasets"], 3)
        self.assertEqual(audit["total_datasets"], 4)
        self.assertEqual(audit["page_count_changes"], 1)
        self.assertEqual(audit["scanned_datasets"], 4)
        self.assertEqual(audit["overlap_datasets"], 2)
        query = self.client.post.call_args_list[2].kwargs["json"]
        self.assertIn(
            {"exposure_start_time": "2026-09-29T20:02:59..2026-09-29T22:00:00"},
            query["conditions"],
        )
        resolved = self.client.post.call_args_list[3].kwargs["json"]
        self.assertEqual(
            resolved["dataset_ids"], [r3["fileSetName"], r4["fileSetName"]]
        )

    def test_shrinking_tail_cannot_cause_an_infinite_poll(self):
        r1 = row(1)
        self.client.post.side_effect = [
            search(r1, count=2),
            listed(item(r1)),
            search(r1),
        ]
        audit = {}
        found = discover(1054, audit=audit)
        self.assertEqual(len(found), 1)
        self.assertEqual(audit["page_count_changes"], 1)
        self.assertEqual(audit["total_datasets"], 1)
        self.assertEqual(audit["search_pages"], 2)

    def test_every_overlapping_row_is_verified_even_before_cursor(self):
        r1 = row(1, exposure_start_time="2026-09-29T20:02:59.8370000")
        r2, r3 = row(2), row(3)
        self.client.post.side_effect = [
            search(r1, r2, count=3),
            listed(item(r1), item(r2)),
            search({**r1, "filedate": "2026-12-28T12:00:00.0000000"}, r2, r3),
        ]
        with patch.object(archive, "_PAGE", 2), self.assertRaises(RevisionChanged):
            discover(1054)

    def test_revised_boundary_and_product_metadata_require_rediscovery(self):
        r1, r2 = row(1), row(2)
        for replies in [
            [
                search(r1, count=2),
                listed(item(r1)),
                search({**r1, "ArchiveFileID": 99}, r2),
            ],
            [search(r1), listed(item(r1, crds_context_used="roman_0105.pmap"))],
            [search(r1), listed(item(r1), item(r1, size=1))],
            [search({**r1, "productLevel": "1"}), listed(item(r1))],
        ]:
            audit = {}
            self.client.post.side_effect = replies
            with self.assertRaises(RevisionChanged):
                discover(1054, audit=audit)
            self.assertFalse(audit["scan_complete"])

    def test_only_partial_server_pages_have_a_request_bound(self):
        # Tiny pages cannot force an arbitrary number of requests even if
        # MAST's estimate of the number of matching exposures grows.
        records = [row(i, productLevel="1", access="RESTRICTED") for i in range(1, 10)]
        self.client.post.side_effect = [
            search(records[0], count=100),
            *[
                search(a, b, count=100)
                for a, b in zip(records[:-1], records[1:], strict=True)
            ],
        ]
        with self.assertRaisesRegex(ArchiveError, "too many incomplete pages"):
            discover(1054, limit=1)
        self.assertEqual(self.client.post.call_count, 6)

    def test_valid_empty_response_distinct_from_incomplete_search(self):
        self.client.post.side_effect = [search(), search(count=3)]
        audit = {}
        self.assertEqual(discover(1420, audit=audit), [])
        self.assertTrue(audit["scan_complete"])
        self.assertEqual(audit["total_datasets"], 0)
        self.assertFalse(audit["complete"])
        self.assertEqual(self.client.post.call_count, 1)
        with self.assertRaises(ArchiveError):
            discover(1420, audit=audit)
        self.assertFalse(audit["scan_complete"])

    def test_exact_exclusive_end_and_position(self):
        first = row(1, ang_sep=0)
        center = row(2, ang_sep=0)
        edge = row(3, ang_sep=0.05)
        final = row(4, ang_sep=0)
        self.client.post.side_effect = [
            search(first, center, edge, final),
            listed(item(center)),
        ]
        audit = {}
        [found] = discover(
            1054,
            start_utc="2026-09-29T16:01:59.838-04:00",
            end_utc="2026-09-29T20:04:59.837Z",
            target=(268.31, -29.27),
            audit=audit,
        )
        self.assertEqual(found.dataset, center["fileSetName"])
        query = self.client.post.call_args_list[0].kwargs["json"]
        self.assertIn(
            {"exposure_start_time": "2026-09-29T20:01:59..2026-09-29T20:05:00"},
            query["conditions"],
        )
        self.assertEqual(query["radius_units"], "arcseconds")
        self.assertEqual(audit["excluded_datasets"], 3)
        self.assertTrue(audit["complete"])
        self.assertEqual(
            self.client.post.call_args.kwargs["json"]["dataset_ids"],
            [center["fileSetName"]],
        )

    def test_one_sided_start_does_not_use_broken_open_interval(self):
        self.client.post.return_value = search()
        discover(1054, start_utc="2026-09-29")
        self.assertIn(
            {"exposure_start_time": ">=2026-09-29T00:00:00"},
            self.client.post.call_args.kwargs["json"]["conditions"],
        )

    def test_mixed_revisions_or_bad_records_fail_closed(self):
        src = row()
        for changes in [
            {"category": "4"},
            {"jdaviz_uri": "http://example.com"},
            {"crds_context_used": "roman_0999.pmap"},
            {"filename": "another_cal.asdf"},
            {"filters": "F213"},
        ]:
            self.client.post.side_effect = [search(src), listed(item(src, **changes))]
            with self.subTest(changes=changes), self.assertRaises(ArchiveError):
                discover(1054)
        for data in [
            [search(src, src)],
            [search(src, count=2), listed(item(src)), search(src, count=2)],
            [search(src, count=2), listed(item(src)), search(row(2), count=3)],
            [search(src), listed(item(src), item(src, size=1))],
            [search(row(detector="WFI01"))],
            [search(row(effective_exposure_time=0.0)), listed(item(src))],
            [search(row(visit_id=int(VISIT)))],
            [search(src), response({"products": None})],
        ]:
            self.client.post.side_effect = data
            with self.assertRaises(ArchiveError):
                discover(1054)

    def test_rate_limit_retry_and_opaque_transport_errors(self):
        self.client.post.side_effect = [
            response(status=429, **{"Retry-After": "3"}),
            search(),
        ]
        self.assertEqual(discover(1054), [])
        self.pause.assert_called_once_with(3, None)
        self.client.post.side_effect = [requests.Timeout("SENSITIVE") for _ in range(4)]
        with self.assertRaises(ArchiveError) as error:
            discover(1054)
        self.assertNotIn("SENSITIVE", str(error.exception))
        self.assertEqual(self.client.post.call_count, 6)

    def test_no_retries_on_schema_error_or_client_error(self):
        for result in [
            response(status=400),
            response({"messages": ["failure"]}),
            response({}),
        ]:
            self.client.post.reset_mock()
            self.client.post.return_value = result
            with self.assertRaises(ArchiveError):
                discover(1054)
            self.assertEqual(self.client.post.call_count, 1)

    def test_request_size_guard_and_cancellation(self):
        self.client.post.return_value = search()
        with (
            patch.object(archive.mast_http, "_MAX_JSON", 8),
            self.assertRaises(ArchiveError),
        ):
            discover(1054)
        self.client.post.reset_mock()

        def stop():
            raise InterruptedError("cancelled")

        with self.assertRaises(InterruptedError):
            discover(1054, cancel=stop)
        self.client.post.assert_not_called()

    def test_small_request_does_not_resolve_unrelated_products(self):
        rows = [row(i) for i in range(1, 21)]
        self.client.post.side_effect = [search(*rows), listed(item(rows[0]))]
        audit = {}
        self.assertEqual(len(discover(1054, limit=1, audit=audit)), 1)
        self.assertLess(
            len(self.client.post.call_args.kwargs["json"]["dataset_ids"]), len(rows)
        )
        self.assertEqual(audit["scanned_datasets"], 1)
        self.assertTrue(audit["truncated"])
