"""noirlab provider search through import"""
import copy
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date
import hashlib
import io
import json
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch
import warnings

import numpy as np
import requests
from astropy.io import fits

from app import noirlab, noirlab_metadata, noirlab_transfers
from app.executions import ReductionCancelled
from app.lco_downloads import DownloadCache
from app.noirlab_metadata import ACKNOWLEDGEMENT, FILTER_ERROR, GEOMETRY_ERROR, LAYOUTS

FIXTURES = Path(__file__).parent / "fixtures" / "noirlab"
TODAY = date(2026, 12, 18)
MARK = 999  #synthetic padding never enters transcoded image
HEADERS = {layout: f"headers-{layout}.json" for layout in LAYOUTS}
HEADERS["ct09m-roi1024"] = "headers-ct09m.json"
#measured light regions kept independent of layout
REGIONS = {
    "ct09m-roi1024": [(1, slice(0, 1023), slice(0, 1024))],
    "ct09m-window11": [(1, slice(0, 1024), slice(30, 1054))],
    "ct09m-window21": [(1, slice(0, 1024), slice(30, 1054))],
    "ct09m-dual": [(1, slice(0, 1023), columns) for columns in (slice(0, 512), slice(612, 1124))],
    "ct09m-upper": [(1, slice(1023, 2046), columns) for columns in (slice(11, 1034), slice(1162, 2185))],
    "ct09m-quad-2x2": [(1, rows, columns) for rows in (slice(0, 511), slice(511, 1022))
                       for columns in (slice(10, 522), slice(650, 1162))],
    "ct09m-quad-1x1": [(1, rows, columns) for rows in (slice(0, 1023), slice(1025, 2048))
                       for columns in (slice(11, 1034), slice(1134, 2157))],
    "y4kcam-2x2": [(1, rows, columns) for rows in (slice(0, 1016), slice(1056, 2072)) for columns in (slice(3, 1017), slice(1055, 2069))],
    "y4kcam-1x1": [(1, rows, columns) for rows in (slice(0, 2032), slice(2072, 4104)) for columns in (slice(3, 2032), slice(2072, 4101))],
    "soi-563": [(index, slice(20, 2048), slice(28, 540) if index % 2 else slice(23, 535)) for index in (1, 2, 3, 4)],
    "soi-567": [(index, slice(20, 2048), slice(28, 540) if index % 2 else slice(27, 539)) for index in (1, 2, 3, 4)],
    "soi-568": [(index, slice(20, 2048), slice(28, 540)) for index in (1, 2, 3, 4)],
}
SKIP = re.compile(r"(SIMPLE|BITPIX|NAXIS\d*|EXTEND|XTENSION|PCOUNT|GCOUNT|BZERO|BSCALE|BLANK|CHECKSUM|DATASUM|"
                  r"Z\w+|COMMENT|HISTORY|TFIELDS|TTYPE\d+|TFORM\d+)")


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


def night(name):
    return fixture(name)[1:]


def fits_header(values):
    header = fits.Header()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for key, value in values.items():
            if not SKIP.fullmatch(key) and value is not None and not isinstance(value, (list, dict)):
                header[key] = value
    return header


def expected_image(layout, arrays):
    """transcoded image built from measured regions"""
    pieces = [arrays[index][rows, columns] for index, rows, columns in REGIONS[layout]]
    if layout.startswith(("y4kcam", "ct09m-quad")):
        return np.vstack([np.hstack(pieces[:2]), np.hstack(pieces[2:])])
    return np.hstack(pieces)


def synthetic(layout, role="science", seed=0, changes=None, level=None):
    """fits.fz with mark outside light regions"""
    headers = copy.deepcopy(fixture(HEADERS[layout]))
    image = 1 if len(headers) > 1 and "DATE-OBS" in headers[1] else 0
    updates = {"bias": {"EXPTIME": 0.}, "flat": {}, "science": {}}[role]
    for key, value in {**updates, **(changes or {})}.items():
        for header in headers:
            if key in header or header is headers[image]:
                header[key] = value
    rng = np.random.default_rng(seed)
    arrays = {index: np.full((values["NAXIS2"], values["NAXIS1"]), MARK, np.uint16) for index, values in enumerate(headers) if index}
    signal = {"science": 400, "bias": 0, "flat": 20000}[role] if level is None else level
    for index, rows, columns in REGIONS[layout]:
        region = arrays[index][rows, columns]
        arrays[index][rows, columns] = rng.integers(1001, 1200, size=region.shape, dtype=np.uint16) + np.uint16(signal)
    hdus = [fits.PrimaryHDU(header=fits_header(headers[0]))]
    hdus += [fits.CompImageHDU(data=arrays[index], header=fits_header(headers[index]), compression_type="RICE_1")
             for index in sorted(arrays)]
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        fits.HDUList(hdus).writeto(buffer, checksum=True)
    merged = {**headers[0], **headers[1]}
    return buffer.getvalue(), arrays, merged


def file_entry(merged, role, md5=None, band="Cousins R"):
    md5 = md5 or hashlib.md5(json.dumps(merged, sort_keys=True, default=str).encode() + role.encode()).hexdigest()
    observed = noirlab.started(merged)
    return {"id": md5, "role": role, "filename": noirlab.filename(md5), "url": noirlab.retrieve_url(md5),
            "observed_at": noirlab.iso(observed), "exposure": float(merged["EXPTIME"]),
            "filter": band if role in {"science", "flat"} else "", "bytes_expected": 1}


class FakeClient:
    def __init__(self, nights=None, headers=None, rows=None):
        self.nights, self.headers, self.rows = nights or {}, headers or {}, rows or []
        self.searches = []
        self.header_calls = []

    def find(self, search, outfields, limit=1000):
        self.searches.append(search)
        return list(self.rows), False

    def position_search(self, ra, dec, radius, night=None):
        self.searches.append((ra, dec, radius, night))
        return [{**row, "obs_type": "object"} for (_, _, day), rows in self.nights.items() if day == night
                for row in rows if row["obs_type"] == "object"], False

    def night_rows(self, telescope, instrument, day):
        return copy.deepcopy(self.nights[(telescope, instrument, day)])

    def header(self, md5):
        self.header_calls.append(md5)
        return self.headers[md5]

    def header_reader(self):
        return nullcontext((self.header, lambda ids: {md5: self.header(md5) for md5 in ids}))


class SearchTests(unittest.TestCase):
    def test_position_search_keeps_only_the_three_raw_imagers_inside_the_radius(self):
        rows = night("position-mixed.json")
        self.assertEqual({row["instrument"] for row in rows},
                         {"ccd_imager", "y4kcam", "spartan", "goodman", "andicam", "decam"})
        client = noirlab.Client()
        with patch.object(client, "find", return_value=(rows, False)) as find:
            found, truncated = client.position_search(148.4166, -45.659, .05)
        self.assertFalse(truncated)
        self.assertEqual({(row["telescope"], row["instrument"]) for row in found}, {("ct09m", "ccd_imager"), ("ct1m", "y4kcam")})
        search = find.call_args.args[0]
        self.assertIn(["instrument", "ccd_imager", "y4kcam", "soi"], search)
        self.assertIn(["proc_type", "raw"], search)
        self.assertIn(["obs_type", "object"], search)
        self.assertIn(["prod_type", "image"], search)
        ra, dec = search[0], search[1]
        self.assertEqual(ra[0], "ra_center")
        self.assertAlmostEqual(dec[1], -45.709)
        self.assertGreater(ra[2] - ra[1], .1)  #widened by 1 over cos dec

    def test_position_search_splits_the_box_at_ra_zero(self):
        client = noirlab.Client()
        with patch.object(client, "find", return_value=([], False)) as find:
            client.position_search(.01, -30, .05)
        spans = [call.args[0][0] for call in find.call_args_list]
        self.assertEqual(len(spans), 2)
        self.assertEqual(spans[0][1], 0)
        self.assertEqual(spans[1][2], 360)

    def test_find_sends_json_and_flags_full_pages(self):
        calls = []

        class Session:
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def request(self, method, url, **arguments):
                calls.append((method, url, arguments))
                body = json.dumps([{"META": {}, "PARAMETERS": {}}] + [{"md5sum": "a" * 32}] * 2).encode()
                return Response(200, body)

        client = noirlab.Client(Session)
        rows, truncated = client.find([["telescope", "ct09m"]], ["md5sum"], 2)
        self.assertTrue(truncated)
        self.assertEqual(len(rows), 2)
        method, url, arguments = calls[0]
        self.assertEqual((method, url), ("POST", noirlab.FIND + "?rectype=file&limit=2"))
        self.assertEqual(arguments["json"], {"outfields": ["md5sum"], "search": [["telescope", "ct09m"]]})
        self.assertEqual(arguments["timeout"], (10, 60))

    def test_same_search_reuses_rows_for_ten_minutes(self):
        calls = []

        def session():
            calls.append(1)
            body = json.dumps([{"META": {}, "PARAMETERS": {}}, {"md5sum": "a" * 32, "caldat": "2018-01-06"}]).encode()
            return SessionReturning(Response(200, body))

        client = noirlab.Client(session)
        search = [["telescope", "ct09m"], ["caldat", "2018-01-06", "2018-01-06"]]
        with patch.object(noirlab.time, "monotonic", return_value=1000.):
            first, _ = client.find(search, ["md5sum"])
            first[0]["caldat"] = "changed"
            second, _ = client.find(search, ["md5sum"])
            client.find([["telescope", "ct1m"]], ["md5sum"])
        self.assertEqual(second[0]["caldat"], "2018-01-06")
        self.assertEqual(len(calls), 2)
        with patch.object(noirlab.time, "monotonic", return_value=1000. + noirlab.SEARCH_SECONDS):
            client.find(search, ["md5sum"])
        self.assertEqual(len(calls), 3)

    def test_outage_answers_try_later(self):
        import os
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"EXOPLANET_WORLD_WORKER_TOKEN": "noirlab-test-token",
                "EXOPLANET_WORLD_WORK_ROOT": temporary + "/work", "EXOPLANET_WORLD_DATA_ROOT": temporary + "/data"}):
            from app import main
            fields = {"target": "WASP-129", "night": "2018-03-04", "instrument": "ccd_imager", "telescope": "ct09m"}
            headers = {"Authorization": "Bearer noirlab-test-token"}
            for error, status in ((noirlab.ArchiveUnavailable("NOIRLab's archive is unavailable. Try again later."), 503),
                                  (ValueError("Choose a NOIRLab sequence from the results."), 422)):
                with patch.object(main.raw_archives, "listing", side_effect=error):
                    self.assertEqual(TestClient(main.app).get("/archives/noirlab", params=fields, headers=headers).status_code, status)
                request = {"job_id": "test-night", "archive_path": "test-night/input.zip", "inspect_only": True,
                           "archive_provider": "noirlab", "archive_run": "e"*64, "archive_query": fields}
                with patch.object(main, "store", main.JobStore()), patch.object(main.raw_archives, "select", side_effect=error):
                    response = TestClient(main.app).post("/jobs", headers=headers, json=request)
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.headers.get("X-Archive-Retry"), "lookup" if status == 503 else None)
                    self.assertEqual(response.json()["detail"], str(error))
                    self.assertIsNone(main.store.get(request["job_id"]))

    def test_archive_errors_are_temporary_and_bad_searches_are_not(self):
        for status, error in ((503, noirlab.ArchiveUnavailable), (429, noirlab.ArchiveUnavailable), (400, ValueError)):
            client = noirlab.Client(lambda: SessionReturning(Response(status, b"{}")))
            with self.assertRaises(error):
                client.find([["telescope", "ct09m"]], ["md5sum"])
        client = noirlab.Client(lambda: SessionReturning(Response(200, b"<html>")))
        with self.assertRaises(noirlab.ArchiveUnavailable):
            client.find([["telescope", "ct09m"]], ["md5sum"])
        with self.assertRaises(ValueError):
            noirlab.Client().find([["telescope", "ct09m"]], ["md5sum"], 0)

    def test_only_a_read_timeout_is_isolated(self):
        for error, expected in ((requests.ReadTimeout(), noirlab.ArchiveReadTimeout),
                                (requests.ConnectTimeout(), noirlab.ArchiveUnavailable)):
            with patch.object(requests.Session, "request", side_effect=error), self.assertRaises(noirlab.ArchiveUnavailable) as result:
                noirlab.Client().night_rows("ct09m", "ccd_imager", "2018-01-06")
            self.assertIs(type(result.exception), expected)

    def test_selection_retries_only_stalled_metadata_and_keeps_the_pinned_files(self):
        rows = fixture("night-soi-2008-08-22.json")
        headers = fixture("headers-soi-563.json")
        run = next(r for r in noirlab.group_runs(rows[1:], today=TODAY) if r["frames"] >= 10)
        expected = noirlab.select(run["id"], run["query"], today=TODAY, source=FakeClient(
            {("soar", "soi", "2008-08-22"): rows[1:]}, {r["md5sum"]: headers for r in rows[1:]}))
        stalled = next(f["id"] for f in expected["files"] if f["role"] == "flat")
        client = noirlab.Client()
        calls = []

        def respond(method, url, **options):
            key = url.split("/")[-2] if method == "GET" else "night"
            calls.append(key)
            if key in ("night", stalled) and calls.count(key) == 1:
                raise requests.ReadTimeout()
            return Response(200, json.dumps(rows if method == "POST" else headers).encode())

        with patch.object(requests.Session, "request", side_effect=respond):
            for _ in range(2):
                self.assertEqual(noirlab.select(run["id"], run["query"], source=client, today=TODAY), expected)
            self.assertEqual(calls.count("night"), 2)
            self.assertEqual(calls.count(stalled), 2)
            self.assertEqual(len(calls), 4 + sum(expected["calibration"].values()))
            self.assertIsNone(client.selection_deadline)

    def test_selection_deadline_includes_all_header_attempts(self):
        client = noirlab.Client()
        with patch.object(noirlab.time, "monotonic", return_value=100.) as now, \
                patch.object(requests.Session, "request", side_effect=requests.ReadTimeout()) as request:
            selected = client.for_selection()
            with self.assertRaises(noirlab.ArchiveReadTimeout):
                selected.header("a" * 32)
            self.assertEqual(request.call_count, 3)
            now.return_value = 177.
            with self.assertRaises(noirlab.ArchiveReadTimeout):
                selected.header("b" * 32)
            self.assertLessEqual(sum(request.call_args.kwargs["timeout"]), 3)
            now.return_value = 180.
            with self.assertRaises(noirlab.ArchiveReadTimeout):
                selected.header("c" * 32)
            self.assertEqual(request.call_count, 6)
            self.assertFalse(client.headers)

    def test_selection_respects_budget_and_server_outages(self):
        client = noirlab.Client()
        for status in (400, 403, 429, 503):
            with patch.object(requests.Session, "request", return_value=Response(status)) as request, self.assertRaises(ValueError):
                client.for_selection().header("f" * 32)
            request.assert_called_once()
        for budget in (False, True):
            client.on_request = (lambda: None) if budget else None
            with patch.object(requests.Session, "request", side_effect=requests.ReadTimeout()) as request, \
                    self.assertRaises(noirlab.ArchiveReadTimeout):
                (client.for_selection() if budget else client).header("d" * 32)
            request.assert_called_once()
            self.assertEqual(request.call_args.kwargs["timeout"], (10, 60))

    def test_header_requests_json_once_per_file(self):
        urls = []

        def session():
            urls.append(1)
            return SessionReturning(Response(200, json.dumps([{"SIMPLE": True}, {"EXTNAME": "im1"}]).encode()))

        client = noirlab.Client(session)
        self.assertEqual(client.header("b" * 32), client.header("b" * 32))
        self.assertEqual(len(urls), 1)
        self.assertEqual(SessionReturning.last[1], f"{noirlab.API}/header/{'b' * 32}/?format=json")

    def test_candidate_nights_need_several_frames(self):
        rows = [{"md5sum": f"{i:032x}", "telescope": "ct09m", "instrument": "ccd_imager", "caldat": "2018-01-06"} for i in range(5)]
        rows += [{"md5sum": f"{i + 9:032x}", "telescope": "soar", "instrument": "goodman", "caldat": "2018-01-06"} for i in range(9)]
        rows += [{"md5sum": f"{i + 30:032x}", "telescope": "ct1m", "instrument": "y4kcam", "caldat": "2009-10-28"} for i in range(4)]
        self.assertEqual(noirlab.candidate_nights(rows), [{"telescope": "ct09m", "instrument": "ccd_imager", "night": "2018-01-06", "frames": 5}])


class Response:
    def __init__(self, status, body=b""):
        self.status_code, self.body = status, body
        self.headers = {"Content-Length": str(len(body))}

    def __enter__(self): return self
    def __exit__(self, *_): return False

    def iter_content(self, size):
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)


class SessionReturning:
    last = None

    def __init__(self, response):
        self.response = response

    def __enter__(self): return self
    def __exit__(self, *_): return False

    def request(self, method, url, **_):
        SessionReturning.last = (method, url)
        return self.response


class SequenceTests(unittest.TestCase):
    def mixed_night(self, durations, soi=False):
        raw = night("night-soi-2008-08-22.json" if soi else "night-ct09m-2018-01-06.json")
        run = next(r for r in noirlab.group_runs(raw, today=TODAY) if r["frames"] >= 10)
        base = next(row for row in raw if row["md5sum"] == run["science_md5"][0])
        start = noirlab.started(base)
        calibration = [row for row in raw if (item := noirlab.frame(row, TODAY)) and item["role"] != "science"]
        rows = [{**base, "md5sum": f"{i+1:032x}", "DATE-OBS": noirlab.iso(start + i * 20),
                 "OBJECT": "WASP-4" if soi else "wasp19b", "EXPTIME": seconds, "exposure": seconds}
                for i, seconds in enumerate(durations)]
        return rows + calibration

    def test_interleaved_and_adjacent_durations_preserve_frames_and_queued_ids(self):
        from app.noirlab_recent import public_run
        for soi, durations in [(True, [4, 5, 6] * 160 + [4, 5] * 45 + [4] * 95),
                               (False, [7] * 56 + [10] * 89)]:
            rows = self.mixed_night(durations, soi)
            headers = fixture("headers-soi-563.json")
            frames = noirlab._night_frames(rows, TODAY)
            original = [r for r in noirlab._group_frames(frames, header=lambda _: headers) if not r["import_error"]]
            self.assertEqual(len(original), len(set(durations)))
            cached, = noirlab.combine_exposures([public_run(run) for run in original])
            run = next(r for r in noirlab.group_runs(rows[::-1], today=TODAY, header=lambda _: headers) if not r["import_error"])
            self.assertEqual(run["id"], cached["id"])
            self.assertEqual(run["exposures"], sorted(set(durations)))
            self.assertEqual(run["frames"], len(durations))
            query = run["query"]
            client = FakeClient({(query["telescope"], query["instrument"], query["night"]): rows},
                                {row["md5sum"]: headers for row in rows})
            manifest = noirlab.select(run["id"], query, source=client, today=TODAY)
            noirlab.check_manifest(manifest)
            science = [item for item in manifest["files"] if item["role"] == "science"]
            self.assertEqual([item["exposure"] for item in science], durations)
            self.assertEqual([item["id"] for item in science], [r["md5sum"] for r in rows[:len(durations)]])
            self.assertEqual(len(manifest["files"]), len(durations) + sum(manifest["calibration"].values()))
            legacy = noirlab.select(original[0]["id"], query, source=client, today=TODAY)
            self.assertEqual(legacy["science_files"], original[0]["science_files"])
            manifest["damaged"] = [manifest["files"].pop(0)]
            noirlab.check_manifest(manifest)
            manifest["damaged"][0]["exposure"] = max(durations)
            with self.assertRaisesRegex(ValueError, "does not match"):
                noirlab.check_manifest(manifest)

    def test_mixed_exposures_require_matching_fields_visits_and_setups(self):
        rows = self.mixed_night([7] * 10 + [10] * 10)
        for change in ({"proposal": "other"}, {"ra_center": 100.}, {"FILTERS": "other"},
                       {"DATE-OBS": rows[0]["DATE-OBS"]}, {"DATE-OBS": "2018-01-07T07:00:00"}):
            altered = [({**r, **change} if 10 <= i < 20 else r) for i, r in enumerate(rows)]
            runs = noirlab.group_runs(altered, today=TODAY)
            self.assertFalse(any(r.get("exposures") for r in runs), change)

    def test_soi_slew_with_unchanged_label_excludes_only_other_field(self):
        from app.noirlab_recent import public_run
        rows = self.mixed_night([4, 5] * 10, soi=True)
        headers = fixture("headers-soi-563.json")
        original, = noirlab.group_runs(rows, today=TODAY, header=lambda _: headers)
        for index in (3, 17, 19):
            rows[index].update(ra_center=50., dec_center=-5.)
        frames = noirlab._night_frames(rows, TODAY)
        parts = noirlab._group_frames(frames, header=lambda _: headers)
        shortened = next(r for r in parts if r["frames"] == 7)
        self.assertEqual(shortened["import_error"], noirlab.TOO_FEW)
        cached, = noirlab.combine_exposures([public_run(run) for run in parts])
        run, = noirlab.group_runs(rows[::-1], today=TODAY, header=lambda _: headers)
        self.assertIsNone(run["import_error"])
        self.assertEqual((run["frames"], run["off_field"], run["exposures"]), (17, 3, [4, 5]))
        self.assertEqual(run["end"], rows[18]["DATE-OBS"])
        self.assertEqual(cached["id"], run["id"])
        self.assertNotEqual(original["id"], run["id"])
        query = run["query"]
        client = FakeClient({(query["telescope"], query["instrument"], query["night"]): rows},
                            {row["md5sum"]: headers for row in rows})
        manifest = noirlab.select(run["id"], query, source=client, today=TODAY)
        noirlab.check_manifest(manifest)
        self.assertEqual([f["id"] for f in manifest["files"] if f["role"] == "science"],
                         [row["md5sum"] for i, row in enumerate(rows[:20]) if i not in (3, 17, 19)])
        for key in (shortened["id"], original["id"]):
            with self.assertRaises(ValueError):
                noirlab.select(key, query, source=client, today=TODAY)

    def test_soi_field_requires_agreement_across_known_pointings(self):
        rows = self.mixed_night([4] * 12, soi=True)
        headers = fixture("headers-soi-563.json")
        for i, row in enumerate(rows[:12]):
            row.update(ra_center=(359.999 if i % 2 else .001) if i < 10 else None)
        intact, = noirlab.group_runs(rows, today=TODAY, header=lambda _: headers)
        self.assertEqual(intact["frames"], 12)
        self.assertIsNone(intact["import_error"])
        for row in rows[:5]:
            row.update(ra_center=50.)
        ambiguous, = noirlab.group_runs(rows, today=TODAY, header=lambda _: headers)
        self.assertEqual(ambiguous["frames"], 12)
        self.assertIn("multiple fields", ambiguous["import_error"])

    def runs(self, name, **arguments):
        return noirlab.group_runs(night(name), today=TODAY, **arguments)

    def test_ct09m_night_groups_one_importable_wasp19_sequence(self):
        runs = self.runs("night-ct09m-2018-01-06.json")
        ready = [run for run in runs if not run["import_error"]]
        self.assertEqual(len(ready), 1)
        run = ready[0]
        science = [row["md5sum"] for row in night("night-ct09m-2018-01-06.json") if row["md5sum"] in run["science_md5"]]
        self.assertEqual(run["id"], hashlib.sha256("\n".join(sorted(science)).encode()).hexdigest())
        self.assertRegex(run["id"], r"^[a-f0-9]{64}$")
        expected = {"provider": "noirlab", "target": "wasp19b", "host": "WASP-19", "host_status": "confirmed", "status": "confirmed",
                    "night": "2018-01-06", "telescope": "CTIO 0.9 m", "site": "CTIO", "camera": "Tek2K", "filter": "Cousins R",
                    "band": "R", "archive_filter": "dia r", "exposure": 15.0, "dataset_scope": "smarts:ccd_imager", "frames": 14,
                    "darks": 0, "calibrated": False, "layout": "ct09m-roi1024", "screened": True,
                    "query": {"target": "wasp19b", "night": "2018-01-06", "telescope": "ct09m", "instrument": "ccd_imager"},
                    "calibration": {"bias": 7, "dark": 0, "flat": 5}}
        self.assertEqual({key: run[key] for key in expected}, expected)
        self.assertRegex(run["start"], r"^2018-01-07T04:\d\d:\d\d\.\d{3}Z$")
        self.assertLess(run["start"], run["end"])
        self.assertGreater(run["span_minutes"], 0)
        self.assertLessEqual(1, run["airmass_min"])
        self.assertLessEqual(run["airmass_min"], run["airmass_max"])
        self.assertGreater(run["seeing"], 0)
        self.assertEqual(run["science_files"], [noirlab.filename(md5) for md5 in run["science_md5"]])
        self.assertTrue(all(noirlab.NAME.fullmatch(name) for name in run["science_files"]))
        entry = run["files"][0]
        self.assertEqual(set(entry), {"id", "role", "filename", "url", "observed_at", "exposure", "filter", "bytes_expected"})
        self.assertEqual(entry["url"], f"https://astroarchive.noirlab.edu/api/retrieve/{entry['id']}/")
        self.assertTrue(entry["observed_at"].endswith("Z"))
        self.assertEqual([item["observed_at"] for item in run["files"]], sorted(item["observed_at"] for item in run["files"]))

    def test_short_sequences_and_other_targets_are_listed_with_reasons(self):
        runs = self.runs("night-ct09m-2018-01-06.json")
        short = [run for run in runs if run["frames"] < 10]
        self.assertTrue(short)
        self.assertTrue(all(run["import_error"] == "Fewer than 10 frames in this sequence." for run in short))
        nebula = [run for run in runs if run["target"] == "horsehead nebula"]
        self.assertTrue(nebula and all("host" not in run for run in nebula))

    def test_host_identity_comes_from_the_pointing_not_the_label(self):
        wasp4 = {"key": "wasp4", "name": "WASP-4", "status": "confirmed", "ra": 353.5629149, "dec": -42.0617794}
        runs = self.runs("night-soi-2008-08-22.json", host=wasp4)
        self.assertTrue(runs)
        self.assertTrue(all(run["host"] == "WASP-4" and run["target"].startswith("science_wasp") for run in runs))
        elsewhere = {**wasp4, "ra": 10.0}
        self.assertEqual(self.runs("night-soi-2008-08-22.json", host=elsewhere), [])

    def test_labels_that_name_no_host_take_the_host_at_the_pointing(self):
        #imports must name host in pointing again
        with patch("app.archive_host_positions.positions", return_value={"wasp4": (353.5629149, -42.0617794)}):
            runs = [run for run in self.runs("night-soi-2008-08-22.json") if run["target"].startswith("science_wasp")]
        self.assertTrue(runs)
        self.assertTrue(all((run["host"], run["host_status"]) == ("WASP-4", "confirmed") for run in runs))
        with patch("app.archive_host_positions.positions", return_value={"wasp4": (353.5629149, -41.8)}):
            runs = [run for run in self.runs("night-soi-2008-08-22.json") if run["target"].startswith("science_wasp")]
        self.assertTrue(runs and all("host" not in run for run in runs))  #different field 0.26 degrees away

    def test_object_frames_labelled_as_calibrations_are_not_importable(self):
        rows = [{**row, "OBJECT": "dflatI"} if row.get("OBJECT") == "wasp19b" else row for row in night("night-ct09m-2018-01-06.json")]
        runs = [run for run in noirlab.group_runs(rows, today=TODAY) if run["target"] == "dflatI"]
        self.assertTrue(runs)
        self.assertTrue(all(run["import_error"] == "This NOIRLab sequence is labelled as a calibration, not a target." for run in runs))
        for label in ("WASP-19", "pointing", "science_wasp", "AU Mic test frame", "HAST35"):  #real target labels
            self.assertIsNone(noirlab.CALIBRATION_LABEL.search(label))

    def test_spectrograph_infrared_and_reduced_rows_are_never_sequences(self):
        rows = night("night-ct09m-2018-01-06.json")
        foreign = []
        for instrument, telescope in (("goodman", "soar"), ("spartan", "soar"), ("andicam", "ct13m"), ("decam", "ct4m")):
            for row in rows[:12]:
                foreign.append({**row, "md5sum": hashlib.md5((instrument + row["md5sum"]).encode()).hexdigest(),
                                "instrument": instrument, "telescope": telescope})
        reduced = [{**row, "md5sum": hashlib.md5(("r" + row["md5sum"]).encode()).hexdigest(), "proc_type": "instcal"} for row in rows[:12]]
        self.assertEqual([run["id"] for run in noirlab.group_runs(rows + foreign + reduced, today=TODAY)],
                         [run["id"] for run in noirlab.group_runs(rows, today=TODAY)])

    def test_embargoed_frames_are_excluded(self):
        rows = night("night-ct09m-2018-01-06.json")
        run = next(run for run in noirlab.group_runs(rows, today=TODAY) if not run["import_error"])
        late = set(run["science_md5"][:3])
        changed = [{**row, "release_date": "4641-11-08"} if row["md5sum"] in late else row for row in rows]
        after = next(item for item in noirlab.group_runs(changed, today=TODAY) if item["target"] == "wasp19b" and item["exposure"] == 15)
        self.assertEqual(after["frames"], run["frames"] - 3)
        self.assertNotEqual(after["id"], run["id"])
        self.assertTrue(late.isdisjoint(after["science_md5"]))
        everything = [{**row, "release_date": "2027-06-01"} for row in rows]
        self.assertEqual(noirlab.group_runs(everything, today=TODAY), [])

    def test_unverified_filters_and_geometries_are_listed_but_not_importable(self):
        rows = night("night-ct09m-2018-01-06.json")
        run = next(run for run in noirlab.group_runs(rows, today=TODAY) if not run["import_error"])
        science = set(run["science_md5"])
        for change, error in (({"FILTERS": "dia u", "FILTER2": "u"}, FILTER_ERROR),
                              ({"FILTERS": "cb r", "FILTER1": "cb"}, FILTER_ERROR),
                              ({"NAXIS1": 2216}, GEOMETRY_ERROR), ({"CCDSUM": "2 2"}, GEOMETRY_ERROR)):
            changed = [{**row, **change} if row["md5sum"] in science else row for row in rows]
            after = next(item for item in noirlab.group_runs(changed, today=TODAY) if set(item["science_md5"]) == science)
            self.assertEqual(after["import_error"], error, change)

    def test_y4kcam_filter_labels_are_case_sensitive(self):
        rows = night("night-y4kcam-2009-10-28.json")
        run = next(run for run in noirlab.group_runs(rows, today=TODAY) if not run["import_error"])
        self.assertEqual((run["filter"], run["telescope"], run["camera"], run["layout"]), ("Cousins I", "CTIO 1.0 m", "Y4KCam", "y4kcam-2x2"))
        self.assertEqual(run["airmass_min"] >= 1, True)  #secz is the only airmass record
        science = set(run["science_md5"])
        changed = [{**row, "FILTERID": "b"} if row["md5sum"] in science else row for row in rows]
        after = next(item for item in noirlab.group_runs(changed, today=TODAY) if set(item["science_md5"]) == science)
        self.assertEqual(after["import_error"], FILTER_ERROR)

    def test_soi_sequences_wait_for_one_header_before_a_verdict(self):
        rows = night("night-soi-2008-08-22.json")
        run = next(run for run in noirlab.group_runs(rows, today=TODAY) if run["frames"] >= 10)
        self.assertEqual((run["layout"], run["screened"]), ("", False))
        headers = fixture("headers-soi-563.json")
        client = FakeClient(headers={md5: headers for md5 in run["science_md5"]})
        screened = next(item for item in noirlab.group_runs(rows, today=TODAY, header=client.header) if item["id"] == run["id"])
        self.assertEqual((screened["layout"], screened["screened"], screened["import_error"]), ("soi-563", True, None))
        self.assertEqual(client.header_calls, [run["science_md5"][0]])
        self.assertEqual((screened["telescope"], screened["site"], screened["camera"], screened["filter"]),
                         ("SOAR 4.1 m", "Cerro Pachón", "SOI", "Cousins I"))


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.rows = night("night-ct09m-2018-01-06.json")
        self.run = next(run for run in noirlab.group_runs(self.rows, today=TODAY) if not run["import_error"])

    def test_chooses_at_most_seven_frames_nearest_the_sequence(self):
        chosen = noirlab.calibration_for(self.run, self.rows, today=TODAY)
        biases = [row for row in self.rows if row["obs_type"] == "zero"]
        self.assertGreater(len(biases), 7)
        self.assertEqual(len(chosen["bias"]), 7)
        middle = (noirlab.stamp(self.run["start"]) + noirlab.stamp(self.run["end"])) / 2
        distances = sorted(abs(noirlab.started(row) - middle) for row in biases)
        self.assertLessEqual(max(abs(item["observed"] - middle) for item in chosen["bias"]), distances[6])
        self.assertEqual(chosen["dark"], [])
        self.assertTrue(chosen["flat"])
        self.assertTrue(all(item["band"] == "R" and "flat" in item["object"].lower() for item in chosen["flat"]))

    def test_dual_tek_prefers_balanced_flats_from_the_same_filter_wheel(self):
        run = {**self.run, "layout": "ct09m-dual", "archive_filter": "dia ov", "band": "V"}
        base = {**self.rows[0], "NAXIS1": 1124, "NAXIS2": 1024, "AMPLIST": "21 22", "TRIMSEC": None,
                "BIASSEC": None, "obs_type": "dflat", "OBJECT": "dflatV", "EXPTIME": 120,
                "FILTER2": "ov", "FNAME2": "OldV", "DATE-OBS": run["start"]}
        bias = {**base, "obs_type": "zero", "md5sum": "b" * 32, "EXPTIME": 0}
        open_flats = [{**base, "md5sum": f"{i:032x}", "FILTER1": "dia", "FILTERS": "dia ov"} for i in range(7)]
        balanced = [{**base, "md5sum": f"{i+7:032x}", "FILTER1": "cb", "FILTERS": "cb ov",
                     "DATE-OBS": "2018-01-07T09:00:00.000"} for i in range(7)]
        other = {**balanced[0], "md5sum": "c" * 32, "FILTER2": "nv", "FNAME2": "VTek2", "FILTERS": "cb nv"}
        selected = noirlab.calibration_for(run, [bias, other, *open_flats, *balanced], today=TODAY)
        self.assertEqual({item["md5"] for item in selected["flat"]}, {row["md5sum"] for row in balanced})
        with self.assertRaisesRegex(ValueError, "bias or flat frames are missing"):
            noirlab.calibration_for(run, [bias, other], today=TODAY)

    def test_sky_flat_rows_that_are_not_flats_are_ignored(self):
        flats = [row for row in self.rows if row["obs_type"] == "sflat"]
        galaxy = {**flats[0], "md5sum": "c" * 32, "OBJECT": "ngc1365"}
        chosen = noirlab.calibration_for(self.run, self.rows + [galaxy], today=TODAY)
        self.assertNotIn("c" * 32, [item["md5"] for item in chosen["flat"]])

    def test_flats_must_share_passband_and_readout(self):
        changed = [{**row, "FILTERS": "dia i", "FILTER2": "i"} if row["obs_type"] == "sflat" else row for row in self.rows]
        with self.assertRaisesRegex(ValueError, "^NOIRLab bias or flat frames are missing for this night.$"):
            noirlab.calibration_for(self.run, changed, today=TODAY)
        changed = [{**row, "CCDSUM": "2 2"} if row["obs_type"] == "zero" else row for row in self.rows]
        with self.assertRaisesRegex(ValueError, "bias or flat frames are missing"):
            noirlab.calibration_for(self.run, changed, today=TODAY)
        embargoed = [{**row, "release_date": "2099-01-01"} if row["obs_type"] == "zero" else row for row in self.rows]
        with self.assertRaisesRegex(ValueError, "bias or flat frames are missing"):
            noirlab.calibration_for(self.run, embargoed, today=TODAY)

    def test_group_size_respects_the_shared_stack_limit(self):
        self.assertEqual(32_000_000 // noirlab.layout_pixels("y4kcam-1x1"), 1)
        self.assertEqual(min(7, 32_000_000 // noirlab.layout_pixels("y4kcam-2x2")), 7)
        rows = night("night-y4kcam-2009-10-28.json")
        run = next(run for run in noirlab.group_runs(rows, today=TODAY) if not run["import_error"])
        chosen = noirlab.calibration_for({**run, "layout": "y4kcam-1x1"},
                                         [{**row, "NAXIS1": 4104, "NAXIS2": 4104, "CCDSUM": "1 1"} for row in rows], today=TODAY)
        self.assertEqual((len(chosen["bias"]), len(chosen["flat"])), (1, 1))

    def test_select_relists_the_night_and_attaches_roles(self):
        client = FakeClient({("ct09m", "ccd_imager", "2018-01-06"): self.rows})
        manifest = noirlab.select(self.run["id"], self.run["query"], source=client, today=TODAY)
        roles = [item["role"] for item in manifest["files"]]
        self.assertEqual(roles, ["science"] * 14 + ["bias"] * 7 + ["flat"] * 5)
        self.assertEqual(manifest["id"], self.run["id"])
        self.assertEqual(manifest["calibration"], {"bias": 7, "dark": 0, "flat": 5})
        self.assertEqual(manifest["rice_tile_rows"], noirlab.RICE_TILE_ROWS)
        self.assertEqual(manifest["acknowledgement"], ACKNOWLEDGEMENT)
        self.assertNotIn("science_md5", manifest)
        self.assertEqual(noirlab.check_manifest(manifest), manifest["files"])
        self.assertEqual(client.header_calls, [])

    def test_select_refuses_changed_sequences(self):
        rows = [row for row in self.rows if row["md5sum"] != self.run["science_md5"][0]]
        client = FakeClient({("ct09m", "ccd_imager", "2018-01-06"): rows})
        with self.assertRaisesRegex(ValueError, "changed"):
            noirlab.select(self.run["id"], self.run["query"], source=client, today=TODAY)
        with self.assertRaisesRegex(ValueError, "results"):
            noirlab.select("x", self.run["query"], source=client, today=TODAY)
        with self.assertRaisesRegex(ValueError, "results"):
            noirlab.select(self.run["id"], {**self.run["query"], "instrument": "goodman"}, source=client, today=TODAY)

    def test_select_reads_each_soi_calibration_header(self):
        rows = night("night-soi-2008-08-22.json")
        headers = fixture("headers-soi-563.json")
        run = next(run for run in noirlab.group_runs(rows, today=TODAY) if run["frames"] >= 10)
        md5s = {row["md5sum"] for row in rows}
        other = fixture("headers-soi-568.json")
        flats = [row["md5sum"] for row in rows if row["obs_type"] == "flat"]
        client = FakeClient({("soar", "soi", "2008-08-22"): rows},
                            {md5: (other if md5 == flats[0] else headers) for md5 in md5s})
        manifest = noirlab.select(run["id"], run["query"], source=client, today=TODAY)
        self.assertEqual(manifest["layout"], "soi-563")
        self.assertNotIn(flats[0], [item["id"] for item in manifest["files"]])
        self.assertGreater(len(client.header_calls), 2)
        client = FakeClient({("soar", "soi", "2008-08-22"): rows},
                            {md5: (other if md5 in flats else headers) for md5 in md5s})
        with self.assertRaisesRegex(ValueError, "bias or flat frames are missing"):
            noirlab.select(run["id"], run["query"], source=client, today=TODAY)

    def test_selection_screens_only_the_pinned_group_and_parses_the_night_once(self):
        rows = night("night-soi-2008-08-22.json")
        run = next(run for run in noirlab.group_runs(rows, today=TODAY) if run["frames"] >= 10)
        original = [row for row in rows if row["md5sum"] in run["science_md5"]]
        unrelated = [{**row, "EXPTIME": 123., "md5sum": f"{i:032x}"} for i, row in enumerate(original)]
        headers = fixture("headers-soi-563.json")
        client = FakeClient({("soar", "soi", "2008-08-22"): rows + unrelated}, {row["md5sum"]: headers for row in rows})
        with patch.object(noirlab, "frame", wraps=noirlab.frame) as parse:
            manifest = noirlab.select(run["id"], run["query"], source=client, today=TODAY)
        self.assertEqual(parse.call_count, len(rows) + len(unrelated))
        checks = [run["science_md5"][0]] + [item["id"] for item in manifest["files"] if item["role"] != "science"]
        self.assertEqual(client.header_calls, checks)
        client.header_calls.clear()
        with self.assertRaisesRegex(ValueError, "changed"):
            noirlab.select("f" * 64, run["query"], source=client, today=TODAY)
        self.assertEqual(client.header_calls, [])

    def test_header_connection_is_scoped_to_selection_and_closes_on_outage(self):
        rows = night("night-soi-2008-08-22.json")
        run = next(run for run in noirlab.group_runs(rows, today=TODAY) if run["frames"] >= 10)
        sessions, closed, calls = [], [], []
        body = json.dumps(fixture("headers-soi-563.json")).encode()

        class Session:
            def __enter__(self):
                sessions.append(self)
                return self

            def __exit__(self, *_):
                closed.append(self)

            def request(self, method, url, **kwargs):
                calls.append((self, url))
                return Response(503 if len(calls) == 3 else 200, body)

        client = noirlab.Client(Session)
        with patch.object(client, "night_rows", return_value=rows), patch.object(client, "on_request") as request:
            with self.assertRaises(noirlab.ArchiveUnavailable):
                noirlab.select(run["id"], run["query"], source=client, today=TODAY)
            self.assertEqual(sessions, closed)
            self.assertEqual(len(sessions), 1)
            manifest = noirlab.select(run["id"], run["query"], source=client, today=TODAY)
            self.assertEqual(sessions, closed)
            self.assertEqual(len(sessions), 2)
            self.assertEqual([session for session, _ in calls], [sessions[0]] * 3 + [sessions[1]] * (len(calls) - 3))
            self.assertEqual(calls[2][1], calls[3][1])
            self.assertEqual(len(calls), sum(manifest["calibration"].values()) + 2)
            self.assertEqual(request.call_count, len(calls))

    def test_cold_soi_headers_use_two_spare_slots_without_changing_the_selection(self):
        rows = night("night-soi-2008-08-22.json")
        run = next(run for run in noirlab.group_runs(rows, today=TODAY) if run["frames"] >= 10)
        headers = fixture("headers-soi-563.json")
        fake = FakeClient({("soar", "soi", "2008-08-22"): rows}, {row["md5sum"]: headers for row in rows})
        expected = noirlab.select(run["id"], run["query"], source=fake, today=TODAY)
        slots, together = threading.BoundedSemaphore(2), threading.Barrier(2)
        calls, closed = [], []
        body = json.dumps(headers).encode()
        test = self

        class Session:
            def __enter__(self): return self
            def __exit__(self, *_): closed.append(self)

            def request(self, method, url, **kwargs):
                md5 = url.split("/")[-2]
                calls.append((self, md5))
                if md5 != fake.header_calls[0]:
                    test.assertFalse(slots.acquire(blocking=False))
                    together.wait(3)
                return Response(200, body)

        client = noirlab.Client(Session)
        with patch.object(client, "night_rows", return_value=rows), patch.object(noirlab, "TRANSFERS", slots):
            for _ in range(2):
                self.assertEqual(noirlab.select(run["id"], run["query"], source=client, today=TODAY), expected)
        self.assertCountEqual([md5 for _, md5 in calls], fake.header_calls)
        self.assertEqual(len({session for session, _ in calls}), 2)
        self.assertTrue(all(session in closed for session, _ in calls))
        self.assertTrue(slots.acquire(blocking=False))
        self.assertTrue(slots.acquire(blocking=False))

    def test_soi_headers_fall_back_to_one_connection_when_transfers_are_busy(self):
        ids = [f"{index:032x}" for index in range(5)]
        for available in (0, 1):
            slots = threading.BoundedSemaphore(available)
            calls = []

            class Session(SessionReturning):
                def request(self, method, url, **kwargs):
                    calls.append(self)
                    return self.response

            client = noirlab.Client(lambda: Session(Response(200, b"[{}]")))
            with patch.object(noirlab, "TRANSFERS", slots), client.header_reader() as (_, read):
                self.assertEqual(list(read(ids)), ids)
            self.assertEqual(len(set(calls)), 1)
            self.assertEqual(len(calls), len(ids))
            self.assertEqual(slots.acquire(blocking=False), bool(available))

    def test_slow_header_allows_refill_until_failure_or_completion(self):
        ids = [f"{index:032x}" for index in range(7)]
        for failure in (False, True):
            slots = threading.BoundedSemaphore(2)
            blocked, finished, resume = threading.Event(), threading.Event(), threading.Event()
            calls, closed = [], []

            class Session:
                def __enter__(self): return self
                def __exit__(self, *_): closed.append(self)

                def request(self, method, url, **kwargs):
                    md5 = url.split("/")[-2]
                    calls.append((self, md5))
                    if md5 == ids[2]:
                        blocked.set()
                        if not resume.wait(5):
                            raise AssertionError("Slow request never released")
                    elif md5 == ids[3] and not blocked.wait(5):
                        raise AssertionError("No request overlapped")
                    if failure and md5 == ids[3]:
                        finished.set()
                        return Response(503)
                    if md5 == ids[-1]:
                        finished.set()
                    return Response(200, json.dumps([{"id": md5}]).encode())

            client = noirlab.Client(Session)
            with self.subTest(failure=failure), patch.object(noirlab, "TRANSFERS", slots), \
                    client.header_reader() as (_, read), ThreadPoolExecutor(1) as pool:
                pending = pool.submit(read, ids)
                try:
                    self.assertTrue(finished.wait(3))
                    self.assertTrue(slots.acquire(timeout=1))
                    self.assertFalse(slots.acquire(blocking=False))
                    slots.release()
                finally:
                    resume.set()
                if failure:
                    with self.assertRaises(noirlab.ArchiveUnavailable):
                        pending.result()
                    self.assertNotIn(ids[3], client.headers)
                else:
                    result = pending.result()
                    self.assertEqual(list(result), ids)
                    self.assertEqual([row[0]["id"] for row in result.values()], ids)
            self.assertCountEqual([key for _, key in calls], ids[:4] if failure else ids)
            self.assertCountEqual(set(session for session, _ in calls), closed)
            self.assertEqual(len(closed), 2)
            self.assertTrue(slots.acquire(blocking=False))
            self.assertTrue(slots.acquire(blocking=False))

    def test_header_pair_outage_releases_slots_and_caches_only_good_headers(self):
        slots = threading.BoundedSemaphore(2)
        ids = [f"{index:032x}" for index in range(4)]
        calls = []

        class Session:
            def __enter__(self): return self
            def __exit__(self, *_): return False

            def request(self, method, url, **kwargs):
                md5 = url.split("/")[-2]
                calls.append(md5)
                return Response(503 if md5 == ids[0] else 200, b"[{}]")

        client = noirlab.Client(Session)
        with patch.object(noirlab, "TRANSFERS", slots), client.header_reader() as (_, read):
            with self.assertRaises(noirlab.ArchiveUnavailable):
                read(ids)
        self.assertCountEqual(calls, ids[:2])
        self.assertEqual(list(client.headers), ids[1:2])
        self.assertTrue(slots.acquire(blocking=False))
        self.assertTrue(slots.acquire(blocking=False))


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient({("ct09m", "ccd_imager", "2018-01-06"): night("night-ct09m-2018-01-06.json"),
                                  ("ct1m", "y4kcam", "2018-01-06"): [], ("soar", "soi", "2018-01-06"): []})
        self.archive = noirlab.Archive(self.client)

    def test_catalogue_hosts_are_found_by_position_on_that_night(self):
        with patch("app.archive_host_positions.position", return_value=(148.4167672, -45.6591078)):
            result = self.archive.listing(target="WASP-19 b", night="2018-01-06", today=TODAY)
        self.assertEqual(self.client.searches[0], (148.4167672, -45.6591078, .05, "2018-01-06"))
        self.assertEqual(result["query"], {"target": "WASP-19 b", "night": "2018-01-06"})
        self.assertIs(result["truncated"], False)
        ready = [run for run in result["runs"] if not run["import_error"]]
        self.assertEqual(len(ready), 1)
        run = ready[0]
        self.assertEqual(run["host"], "WASP-19")
        self.assertNotIn("files", run)
        self.assertNotIn("science_md5", run)
        self.assertEqual(noirlab.query(**run["query"]), run["query"])  #dispatcher validates it again
        self.assertEqual(set(run["query"]), {"target", "night", "telescope", "instrument"})
        manifest = self.archive.select(run["id"], noirlab.query(**run["query"]), today=TODAY)
        self.assertEqual(manifest["id"], run["id"])
        self.assertEqual(len(manifest["files"]), 14 + 7 + 5)

    def test_other_targets_match_the_archive_label(self):
        with patch("app.archive_host_positions.position", return_value=None):
            result = self.archive.listing(target="Horsehead Nebula", night="2018-01-06", today=TODAY)
        self.assertTrue(result["runs"])
        self.assertTrue(all(run["target"] == "horsehead nebula" for run in result["runs"]))
        self.assertEqual(len(self.client.searches), 0)

    def test_listing_validates_its_input(self):
        for target, day in (("", "2018-01-06"), ("WASP-19", "2018-13-01"), ("<script>", "2018-01-06"), ("WASP-19", "1980-01-01")):
            with self.assertRaises(ValueError):
                self.archive.listing(target=target, night=day)
        with self.assertRaisesRegex(ValueError, "results"):
            noirlab.query("wasp19b", "2018-01-06", "ct09m", "y4kcam")


class TranscodeTests(unittest.TestCase):
    def check(self, layout, role="science", band="Cousins R", **changes):
        data, arrays, merged = synthetic(layout, role, changes=changes)
        entry = file_entry(merged, role, band=band)
        stored, header = noirlab.transcode(data, entry, target=merged.get("OBJECT"), layout=layout)
        with fits.open(io.BytesIO(stored)) as hdus:
            self.assertEqual(len(hdus), 2)
            self.assertIsInstance(hdus[1], fits.CompImageHDU)
            self.assertEqual(hdus[1].compression_type, "RICE_1")
            self.assertEqual(hdus[1].tile_shape, (noirlab.RICE_TILE_ROWS, LAYOUTS[layout]["shape"][1]))
            pixels = hdus[1].data
        expected = expected_image(layout, arrays)
        self.assertEqual(pixels.shape, LAYOUTS[layout]["shape"])
        self.assertEqual(pixels.dtype, expected.dtype)
        self.assertTrue(np.array_equal(pixels, expected))  #lossless in measured geometry
        self.assertFalse((pixels == MARK).any())  #no overscan prescan or unread rows
        self.assertEqual((header["NAXIS2"], header["NAXIS1"]), LAYOUTS[layout]["shape"])
        self.assertEqual(header["NLLAYOUT"], layout)
        self.assertEqual(header["NLROLE"], role)
        self.assertEqual(header["NLMD5"], entry["id"])
        self.assertEqual(header["NLSRCSHA"], hashlib.sha256(data).hexdigest())
        self.assertEqual(header["TIMESYS"], "UTC")
        for key in ("CTYPE1", "CRVAL1", "CD1_1", "WAT0_001", "DATASEC", "BIASSEC", "TRIMSEC", "DETSEC", "LATITUDE", "LONGITUD"):
            self.assertNotIn(key, header)
        self.assertTrue(any("Exoplanet World: NOIRLab" in str(line) for line in header["HISTORY"]))
        return header, merged

    def test_ct09m_keeps_the_1024_region_without_overscan_or_the_charge_row(self):
        header, _ = self.check("ct09m-roi1024")
        self.assertEqual((header["FILTER"], header["NLBAND"], header["OBJECT"]), ("Cousins R", "R", "wasp19b"))
        self.assertEqual((header["SITELAT"], header["SITELONG"], header["SITEELEV"]), (-30.1697, -70.8065, 2207))
        self.assertEqual(header["PIXSCALE"], .401)
        self.assertEqual(header["DATE-OBS"], "2018-01-07T04:39:59.936")
        self.assertTrue(1 <= header["AIRMASS"] <= 3)
        self.check("ct09m-roi1024", "bias")
        self.check("ct09m-roi1024", "flat")

    def test_science_frames_record_the_catalogue_host(self):
        data, _, merged = synthetic("ct09m-roi1024", "science")
        _, header = noirlab.transcode(data, file_entry(merged, "science", band="Cousins R"), target="wasp19b",
                                      layout="ct09m-roi1024", host="WASP-19")
        self.assertEqual(header["NLHOST"], "WASP-19")
        header, _ = self.check("ct09m-roi1024")
        self.assertNotIn("NLHOST", header)
        data, _, merged = synthetic("ct09m-roi1024", "bias")
        _, header = noirlab.transcode(data, file_entry(merged, "bias"), layout="ct09m-roi1024", host="WASP-19")
        self.assertNotIn("NLHOST", header)

    def test_tek_windows_and_split_readouts_preserve_pixels_and_settings(self):
        for layout, band, scale, gain, noise in (
                ("ct09m-dual", "Johnson V", .401, "3", "12"),
                ("ct09m-window11", "Johnson V", .401, "1.5", "3.5"),
                ("ct09m-window21", "Johnson V", .401, "3.1", "4.7"),
                ("ct09m-upper", "Cousins R", .401, "", "4.1"),
                ("ct09m-quad-1x1", "Johnson B", .401, "3", "12"),
                ("ct09m-quad-2x2", "Cousins I", .802, "", "")):
            with self.subTest(layout=layout):
                header, _ = self.check(layout, band=band, **{"DATE-OBS": "2013-01-05T01:12:3.856"})
                self.assertEqual(header["DATE-OBS"], "2013-01-05T01:12:03.856")
                self.assertEqual(header["PIXSCALE"], scale)
                self.assertFalse(any(re.fullmatch(r"(?:A?[BD]|[ACT])SEC\d\d", key) for key in header))
                setup = {**noirlab_metadata.metadata(header), **noirlab_metadata.site(header)}
                equipment = noirlab_metadata.equipment_from_metadata(setup)
                self.assertEqual((equipment["gain"], equipment["readout_noise"]), (gain, noise))
                self.check(layout, "flat", band=band)
                self.check(layout, "bias")

    def test_upper_detector_requires_the_verified_sequence_even_on_restore(self):
        headers = fixture(HEADERS["ct09m-upper"])
        base = {**headers[0], **headers[1], "telescope": "ct09m", "instrument": "ccd_imager",
                "caldat": "2014-02-12", "release_date": "2015-02-13", "proc_type": "raw", "obs_type": "object"}
        rows = [{**base, "md5sum": f"{i:032x}"} for i in range(10)]
        rows += [{**base, "md5sum": "b" * 32, "obs_type": "bias", "EXPTIME": 0},
                 {**base, "md5sum": "f" * 32, "obs_type": "dome flat", "FILTER1": "cb"}]
        run = noirlab.group_runs(rows)[0]
        self.assertEqual(run["import_error"], GEOMETRY_ERROR)
        with patch.dict(LAYOUTS["ct09m-upper"], verified_sequence=run["id"]):
            manifest = noirlab.select(run["id"], run["query"], source=FakeClient(nights={("ct09m", "ccd_imager", "2014-02-12"): rows}))
            self.assertEqual(manifest["layout"], "ct09m-upper")
            self.assertEqual(len(noirlab.check_manifest(manifest)), 12)
            rows[0]["md5sum"] = "a" * 32
            self.assertEqual(noirlab.group_runs(rows)[0]["import_error"], GEOMETRY_ERROR)
        with self.assertRaisesRegex(ValueError, "geometry"):
            noirlab.check_manifest(manifest)

    def test_legacy_filter_identity_survives_selection_and_download(self):
        headers = fixture(HEADERS["ct09m-window21"])
        base = {**headers[0], **headers[1], "telescope": "ct09m", "instrument": "ccd_imager",
                "caldat": "2004-10-30", "release_date": "2006-10-31", "proc_type": "raw", "obs_type": "object"}
        rows = [{**base, "md5sum": f"{i:032x}"} for i in range(10)]
        rows += [{**base, "md5sum": "b" * 32, "obs_type": "bias", "EXPTIME": 0},
                 {**base, "md5sum": "f" * 32, "obs_type": "dome flat", "FILTER1": "cb", "FNAME2": "Vtek#1"}]
        run = noirlab.group_runs(rows)[0]
        self.assertEqual(run["import_error"], noirlab.MISSING_CALIBRATION)
        rows.append({**rows[-1], "md5sum": "c" * 32, "FNAME2": base["FNAME2"]})
        run = noirlab.group_runs(rows)[0]
        self.assertIsNone(run["import_error"])
        self.assertEqual(run["calibration"]["flat"], 1)
        data, _, _ = synthetic(run["layout"], changes={"FNAME2": "Vtek#1"})
        with self.assertRaisesRegex(ValueError, "does not match"):
            noirlab.transcode(data, run["files"][0], layout=run["layout"])

    def test_y4kcam_assembles_four_amplifiers_for_both_binnings(self):
        header, merged = self.check("y4kcam-2x2", band="Cousins I")
        self.assertEqual(header["FILTER"], "Cousins I")
        self.assertEqual(header["FILTPOS"], merged["FILTER"])  #wheel position kept under another key
        self.assertEqual(header["AIRMASS"], merged["SECZ"])
        self.assertEqual(header["PIXSCALE"], .578)
        self.check("y4kcam-2x2", "bias")
        self.check("y4kcam-1x1", "flat", band="Cousins R")

    def test_soi_places_four_amplifiers_by_detector_section(self):
        header, merged = self.check("soi-563", band="Cousins I")
        self.assertEqual(merged["TIMESYS"], "UTC approximate")
        self.assertNotIn("MJD-OBS", header)  #archive copy records only integer day
        self.assertNotIn("GAIN", header)  #stands in for unknown
        self.assertNotIn("CCDNAME", header)  #differs between the two ccds
        self.assertEqual((header["SITELAT"], header["SITEELEV"]), (-30.2379, 2713))
        self.check("soi-563", "bias")
        self.check("soi-567", band="Sloan g")
        self.check("soi-567", "flat", band="Sloan g")
        self.check("soi-567", "bias")
        self.check("soi-568", "flat", band="Cousins I")

    def test_frames_that_do_not_match_the_selection_are_refused(self):
        data, _, merged = synthetic("ct09m-roi1024")
        entry = file_entry(merged, "science")
        for change in ({"observed_at": noirlab.iso(noirlab.started(merged) + 1.5)}, {"exposure": 30.0}, {"filter": "Cousins I"}):
            with self.assertRaisesRegex(ValueError, "does not match the selected sequence"):
                noirlab.transcode(data, {**entry, **change}, target="wasp19b")
        with self.assertRaisesRegex(ValueError, "does not match"):
            noirlab.transcode(data, entry, target="wasp4")
        with self.assertRaisesRegex(ValueError, "mixes detector configurations"):
            noirlab.transcode(data, entry, layout="y4kcam-2x2")
        with self.assertRaisesRegex(ValueError, "does not match"):
            noirlab.transcode(data, {**entry, "role": "bias", "filter": ""})

    def test_calibration_frames_must_look_like_their_role(self):
        data, _, merged = synthetic("ct09m-roi1024", "flat", level=60000)
        with self.assertRaisesRegex(ValueError, "saturated or underexposed"):
            noirlab.transcode(data, file_entry(merged, "flat"))
        data, _, merged = synthetic("ct09m-roi1024", "flat", level=100)
        with self.assertRaisesRegex(ValueError, "saturated or underexposed"):
            noirlab.transcode(data, file_entry(merged, "flat"))
        data, _, merged = synthetic("ct09m-roi1024", "bias", level=5000)
        with self.assertRaisesRegex(ValueError, "bias frame records light"):
            noirlab.transcode(data, file_entry(merged, "bias"))

    def test_damaged_truncated_and_unknown_files_are_refused(self):
        data, _, merged = synthetic("ct09m-roi1024")
        entry = file_entry(merged, "science")
        damaged = bytearray(data)
        damaged[-5000] ^= 0xFF
        with self.assertRaises(noirlab.DamagedImage):
            noirlab.transcode(bytes(damaged), entry)
        with self.assertRaises(noirlab.DamagedImage):
            noirlab.transcode(data[:-6000], entry)
        with self.assertRaises(noirlab.DamagedImage):
            noirlab.transcode(b"SIMPLE  = T", entry)
        changed, _, merged = synthetic("ct09m-roi1024", changes={"AMPLIST": "11 12 21 22"})
        with self.assertRaisesRegex(ValueError, "geometry is not verified"):
            noirlab.transcode(changed, file_entry(merged, "science"))
        changed, _, merged = synthetic("y4kcam-2x2", changes={"CLIENTRC": "/home/dts/Config/osu4k_1amp.icf"})
        with self.assertRaisesRegex(ValueError, "geometry is not verified"):
            noirlab.transcode(changed, file_entry(merged, "science", band="Cousins I"))


class FakeCache:
    saved = {}
    last = None

    def __init__(self, root, manifest, *, provider="lco"):
        if provider != "noirlab":
            raise AssertionError(provider)
        self.root, self.manifest = root, manifest
        self.written, self.written_bytes, self.published = {}, 0, None
        self.verified = {}
        self.names = {f"{noirlab.FOLDERS[item['role']]}/{item['filename']}" for item in manifest["files"]}
        FakeCache.last = self

    def read_verified(self, frame, limit):
        data = FakeCache.saved.get(frame["filename"])
        if data:
            digest = hashlib.sha256(data).hexdigest()
            self.verified[noirlab.FOLDERS[frame["role"]] + "/" + frame["filename"]] = (frame["filename"], digest)
            return data, digest

    def write(self, frame, data, digest):
        assert hashlib.sha256(data).hexdigest() == digest
        self.written[frame["filename"]] = data
        self.verified[noirlab.FOLDERS[frame["role"]] + "/" + frame["filename"]] = (frame["filename"], digest)
        self.written_bytes += len(data)

    def publish(self, manifest):
        self.published = manifest
        (self.root / "dataset").mkdir()
        (self.root / "dataset" / noirlab.PROVENANCE).write_text(json.dumps(manifest))


class FakeSession:
    responses = {}
    requested = []
    lock = threading.Lock()

    def __enter__(self): return self
    def __exit__(self, *_): return False

    def get(self, url, **arguments):
        assert arguments["allow_redirects"] is False and arguments["stream"] is True
        with FakeSession.lock:
            FakeSession.requested.append(url)
            queue = FakeSession.responses[url]
            status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        return Response(status, body)


class FrameQueueTests(unittest.TestCase):
    def test_balances_remaining_work_without_starving_either_import(self):
        for count, expected in ((5, 2), (100, 4)):
            admitted, started = threading.Event(), threading.Event()
            full, ready = threading.Barrier(7), threading.Barrier(7)
            lock, occupied = threading.Lock(), []
            with ThreadPoolExecutor(max_workers=6) as workers:
                class Queue(noirlab_transfers.FrameQueue):
                    _workers = workers
                    _waiting = {}

                def hold():
                    full.wait(10)
                    self.assertTrue(admitted.wait(10))

                def fetch(index, session, stopped):
                    with lock:
                        occupied.append((session, index))
                    if not started.is_set():
                        ready.wait(10)
                        self.assertTrue(started.wait(10))
                    return session, index

                blockers = [workers.submit(hold) for _ in range(6)]
                try:
                    full.wait(10)
                    large = Queue([{"bytes_expected": 12 * 1024**2}] * 5)
                    small = Queue([{"bytes_expected": 1024**2}] * count)
                    jobs = [queue.submit(fetch, i, label, None)
                            for label, queue in (("large", large), ("small", small)) for i in range(5)]
                    admitted.set()
                    ready.wait(10)
                    self.assertEqual((large.active, small.active), (expected, 6 - expected))
                    self.assertCountEqual(occupied, [("large", i) for i in range(expected)]
                                          + [("small", i) for i in range(6 - expected)])
                finally:
                    admitted.set()
                    started.set()
                for job in blockers:
                    job.result(timeout=10)
                self.assertEqual([job.result(timeout=10) for job in jobs],
                                 [(label, i) for label in ("large", "small") for i in range(5)])
            self.assertEqual((large.active, large.remaining, small.active), (0, 0, 0))
            self.assertFalse(Queue._waiting)

    def test_cancelled_or_failed_work_releases_workers_and_sessions(self):
        release, entered = threading.Event(), threading.Event()
        called = []

        def fetch(index, session, stopped):
            called.append(index)
            if index == 0:
                entered.set()
                self.assertTrue(release.wait(10))
            if index == 2:
                raise ValueError("invalid image")
            return index

        with ThreadPoolExecutor(max_workers=1) as workers:
            class Queue(noirlab_transfers.FrameQueue):
                _workers = workers
                _waiting = {}

            queue = Queue([{}, {"bytes_expected": None}, {}, {}])
            first, cancelled, failed, last = [queue.submit(fetch, i, None, None) for i in range(4)]
            try:
                self.assertTrue(entered.wait(10))
                self.assertFalse(first.cancel())
                self.assertTrue(cancelled.cancel())
            finally:
                release.set()
            self.assertEqual(first.result(timeout=10), 0)
            with self.assertRaisesRegex(ValueError, "invalid image"):
                failed.result(timeout=10)
            self.assertEqual(last.result(timeout=10), 3)
        self.assertEqual(called, [0, 2, 3])
        self.assertEqual(queue.active, 0)
        self.assertFalse(Queue._waiting)
        with self.assertRaises(RuntimeError):
            queue.submit(fetch, 0, None, None)
        self.assertFalse(Queue._waiting)


class TransferTests(unittest.TestCase):
    @patch("app.noirlab_transfers.available_memory", return_value=8 * 1024**3)
    def test_later_jobs_reuse_only_eligible_small_originals(self, memory):
        cache = noirlab_transfers.PublicTransfers()
        a, b = ({"id": name, "role": "science", "bytes_expected": n} for name, n in (("a", 3), ("b", 4)))
        manifest = {"id": "run", "files": [a, b]}
        source = Future()
        with patch("app.noirlab_transfers.SMALL_FRAME", 3):
            cache.watch("first", manifest, source)
            for item, value in ((a, b"abc"), (b, b"abcd")):
                self.assertIsNone(cache.take("first", "run", item))
                cache.offer("first", "run", item, value)
            source.set_result(None)
        self.assertEqual(cache.used, 3)
        self.assertIsNone(cache.take("unknown", "run", a))
        for job, run, item in (("first", "run", a), ("other", "different", a), ("other", "run", b),
                               ("other", "run", {**a, "role": "bias"}), ("other", "run", {**a, "bytes_expected": 4})):
            future = Future()
            cache.watch(job, {"id": run, "files": [item]}, future)
            self.assertIsNone(cache.take(job, run, item))
            future.cancel()
        self.assertEqual(cache.used, 3)
        future = Future()
        cache.watch("next", manifest, future)
        self.assertEqual(cache.take("next", "run", a), b"abc")
        self.assertIsNone(cache.take("next", "run", a))
        future.set_result(None)
        self.assertEqual(cache.used, 0)

    @patch("app.noirlab_transfers.monotonic", return_value=10)
    @patch("app.noirlab_transfers.available_memory", return_value=8 * 1024**3)
    def test_pending_transfers_take_priority_and_unused_originals_expire(self, memory, clock):
        cache = noirlab_transfers.PublicTransfers()
        cache.limit = 7
        a, b, c = ({"id": name, "role": "science", "bytes_expected": n}
                   for name, n in (("a", 3), ("b", 3), ("c", 5)))
        manifest = {"id": "run", "files": [a, b, c]}

        def remember(item, data):
            future = Future()
            cache.watch("first", manifest, future)
            self.assertIsNone(cache.take("first", "run", item))
            cache.offer("first", "run", item, data)
            future.set_result(None)

        remember(a, bytearray(b"abc"))
        self.assertEqual(cache.used, 0)
        remember(a, b"abc")
        remember(b, b"def")
        self.assertEqual(cache.used, 6)
        waiting = Future()
        cache.watch("next", {"id": "run", "files": [c]}, waiting)
        cache.offer("source", "run", c, b"hello")
        self.assertEqual(cache.used, 5)
        remember(a, b"abc")
        self.assertEqual(cache.used, 5)
        self.assertEqual(cache.take("next", "run", c), b"hello")
        waiting.set_result(None)
        self.assertEqual(cache.used, 0)
        with patch("app.noirlab_transfers.MAX_RECENT", 1):
            remember(a, b"abc")
            remember(b, b"def")
        self.assertEqual(cache.used, 3)
        clock.return_value += noirlab_transfers.MAX_AGE
        recipient = Future()
        cache.watch("third", manifest, recipient)
        self.assertIsNone(cache.take("third", "run", b))
        recipient.cancel()
        remember(a, b"abc")
        clock.return_value += noirlab_transfers.MAX_AGE
        cache.cleanup()
        self.assertEqual(cache.used, 0)
        remember(a, b"abc")
        memory.return_value = None
        cache.cleanup()
        self.assertEqual(cache.used, 0)

    def test_only_anonymous_unrestricted_direct_downloads_can_be_shared(self):
        url = noirlab.retrieve_url("a" * 32)
        response = requests.Response()
        response.status_code = 200
        response.request = requests.Request("GET", url).prepare()
        self.assertTrue(noirlab_transfers.shareable(response, url))
        self.assertFalse(noirlab_transfers.shareable(response, url + "other"))
        for field in ("Authorization", "Cookie", "X-Account"):
            with patch.dict(response.request.headers, {field: "private"}):
                self.assertFalse(noirlab_transfers.shareable(response, url))
        for field, value in (("Cache-Control", "private"), ("Cache-Control", "no-store"), ("Pragma", "no-cache"),
                             ("Set-Cookie", "private"), ("Vary", "*"), ("Expires", "0"), ("Age", "60")):
            with patch.dict(response.headers, {field: value}):
                self.assertFalse(noirlab_transfers.shareable(response, url))
        response.status_code = 403
        self.assertFalse(noirlab_transfers.shareable(response, url))

    def test_archive_vary_requires_identical_anonymous_requests(self):
        url = noirlab.retrieve_url("c" * 32)
        response = requests.Response()
        response.status_code = 200
        with requests.Session() as session:
            session.trust_env = False
            response.request = session.prepare_request(requests.Request("GET", url))
            for vary in ("Accept, Cookie, origin", " ORIGIN,cookie, Accept , Accept-Encoding ", "Accept-Encoding"):
                response.headers["Vary"] = vary
                self.assertTrue(noirlab_transfers.shareable(response, url, session=session))
                self.assertTrue(noirlab_transfers.public_request(session, url))
            for vary in ("Accept, *, Cookie", "X-Account", "Cookie, ", "Origin,Authorization"):
                response.headers["Vary"] = vary
                self.assertFalse(noirlab_transfers.shareable(response, url, session=session))
            response.headers["Vary"] = "Accept, Cookie, origin"
            for name, value in (("Origin", "https://example.org"), ("Cookie", "a=1"),
                                ("Accept", "image/fits"), ("Accept-Encoding", "identity")):
                with patch.dict(session.headers, {name: value}):
                    response.request = session.prepare_request(requests.Request("GET", url))
                    self.assertFalse(noirlab_transfers.shareable(response, url, session=session))
                    self.assertFalse(noirlab_transfers.public_request(session, url))
            response.request = session.prepare_request(requests.Request("GET", url))
            session.cert = "private"
            self.assertFalse(noirlab_transfers.shareable(response, url, session=session))
            self.assertFalse(noirlab_transfers.public_request(session, url))
            session.cert = None
            session.cookies.set("id", "private")
            self.assertFalse(noirlab_transfers.public_request(session, url))

    @patch("app.noirlab_transfers.available_memory", return_value=8 * 1024**3)
    def test_matching_pending_files_only_and_single_use(self, memory):
        pool = noirlab_transfers.PublicTransfers()
        frame = {"role": "science", "id": "a", "bytes_expected": 3}
        manifest = {"id": "run", "files": [frame]}
        future = Future()
        pool.offer("first", "run", frame, b"abc")
        pool.watch("next", manifest, future)
        for job, run, change in (("next", "run", {}), ("first", "other", {}), ("first", "run", {"role": "flat"}),
                                 ("first", "run", {"id": "b"}), ("first", "run", {"bytes_expected": 2})):
            pool.offer(job, run, {**frame, **change}, b"abc")
        self.assertEqual(pool.used, 0)
        pool.offer("first", "run", frame, b"abc")
        self.assertIsNone(pool.take("different", "run", frame))
        self.assertIsNone(pool.take("next", "other", frame))
        with ThreadPoolExecutor(max_workers=2) as readers:
            values = list(readers.map(lambda _: pool.take("next", "run", frame), range(2)))
        self.assertCountEqual(values, [b"abc", None])
        pool.offer("first", "run", frame, b"abc")
        self.assertEqual(pool.used, 0)
        future.set_result(None)
        self.assertFalse(pool.pending)

    @patch("app.noirlab_transfers.available_memory", return_value=8 * 1024**3)
    def test_pressure_capacity_expiry_and_cancellation(self, memory):
        pool = noirlab_transfers.PublicTransfers()
        pool.limit = 3
        a, b = ({"role": "science", "id": label, "bytes_expected": 3} for label in "ab")
        manifest = {"id": "run", "files": [a, b]}
        first, second = Future(), Future()
        pool.watch("one", manifest, first)
        with patch("app.noirlab_transfers.monotonic", return_value=1):
            pool.offer("source", "run", a, b"abc")
            pool.offer("source", "run", b, b"def")
        self.assertEqual(pool.used, 3)
        self.assertIsNone(pool.take("one", "run", b))
        with patch("app.noirlab_transfers.monotonic", return_value=1801):
            self.assertIsNone(pool.take("one", "run", a))
        first.set_result(None)
        pool.watch("two", manifest, second)
        memory.return_value = 1024**3
        pool.offer("source", "run", a, b"abc")
        self.assertEqual(pool.used, 0)
        memory.return_value = 8 * 1024**3
        pool.offer("source", "run", b, b"def")
        self.assertEqual(pool.used, 3)
        memory.return_value = None
        pool.offer("source", "run", a, b"abc")
        self.assertEqual(pool.used, 0)
        memory.return_value = 8 * 1024**3
        pool.offer("source", "run", a, b"abc")
        self.assertEqual(pool.used, 3)
        second.cancel()
        self.assertEqual(pool.used, 0)
        self.assertFalse(pool.pending)


class ImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        frames, bodies = [], {}
        base = noirlab.stamp("2018-01-07T04:39:59.936Z")
        for index in range(12):
            moment = noirlab.iso(base + 20 * index)[:-1]
            data, _, merged = synthetic("ct09m-roi1024", seed=index, changes={"DATE-OBS": moment})
            frames.append({**file_entry(merged, "science", md5=hashlib.md5(b"s%d" % index).hexdigest()), "bytes_expected": len(data)})
            bodies[frames[-1]["url"]] = data
        for role, md5 in (("bias", "b" * 32), ("flat", "f" * 32)):
            data, _, merged = synthetic("ct09m-roi1024", role, seed=50)
            frames.append({**file_entry(merged, role, md5=md5), "bytes_expected": len(data)})
            bodies[frames[-1]["url"]] = data
        science = [item["id"] for item in frames if item["role"] == "science"]
        cls.manifest = {"id": noirlab.run_id(science), "provider": "noirlab", "target": "wasp19b", "layout": "ct09m-roi1024",
                        "night": "2018-01-06", "files": frames}
        cls.bodies = bodies

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        (self.root / noirlab.MANIFEST).write_text(json.dumps(self.manifest))
        FakeSession.responses = {url: [(200, body)] for url, body in self.bodies.items()}
        FakeSession.requested = []
        FakeCache.saved = {}
        self.progress = []
        self.patches = [patch("app.lco_downloads.DownloadCache", FakeCache), patch("app.noirlab.requests.Session", FakeSession),
                        patch("app.archive_downloads.download_workers", return_value=1),
                        patch("app.lco_resources.check_import_space"), patch.object(noirlab, "DOWNLOAD_WAITS", (0, 0, 0))]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.directory.cleanup()

    def run_import(self, cancelled=None):
        noirlab.import_archive(self.root, lambda percent, message: self.progress.append(message), cancelled or threading.Event())
        return FakeCache.last

    def test_prioritizes_calibration_and_publishes_provenance_in_manifest_order(self):
        cache = self.run_import()
        files = self.manifest["files"]
        order = files[:4] + files[-2:] + files[4:-2]
        self.assertEqual(FakeSession.requested, [item["url"] for item in order])
        self.assertEqual(list(cache.written), [item["filename"] for item in order])
        published = cache.published
        self.assertEqual(published["acknowledgement"], ACKNOWLEDGEMENT)
        self.assertNotIn("files", {key for key in self.manifest if key != "files"})
        self.assertEqual(len(published["files"]), len(files))
        folders = {"science": "science", "bias": "bias", "flat": "flats"}
        for item, record in zip(files, published["files"]):
            self.assertEqual({key: record[key] for key in item if key != "url"}, {key: item[key] for key in item if key != "url"})
            self.assertNotIn("url", record)
            self.assertEqual(record["path"], f"{folders[item['role']]}/{item['filename']}")
            stored = cache.written[item["filename"]]
            self.assertEqual((record["bytes"], record["sha256"]), (len(stored), hashlib.sha256(stored).hexdigest()))
            self.assertEqual(record["source_sha256"], hashlib.sha256(self.bodies[item["url"]]).hexdigest())
            self.assertIn("ct09m-roi1024", record["transform"])
        self.assertIn("Downloading NOIRLab FITS 0 of 14", self.progress)
        self.assertIn("Downloading NOIRLab FITS 14 of 14", self.progress)
        self.run_import()  #published so nothing more to do
        self.assertEqual(len(FakeSession.requested), len(files))

    def test_the_manifest_host_reaches_every_science_frame(self):
        manifest = {**self.manifest, "host": "WASP-19"}
        (self.root / noirlab.MANIFEST).write_text(json.dumps(manifest))
        cache = self.run_import()
        for item in manifest["files"]:
            with fits.open(io.BytesIO(cache.written[item["filename"]])) as hdus:
                self.assertEqual(hdus[1].header.get("NLHOST"), "WASP-19" if item["role"] == "science" else None)

    def test_browser_reuses_only_current_verified_science_checks(self):
        from app import inspector, file_integrity
        with patch("app.lco_downloads.DownloadCache", DownloadCache):
            self.run_import()
        dataset = self.root / "dataset"
        source = dataset / noirlab.PROVENANCE
        options = dict(archive=source, dataset=dataset, output=self.root / "output",
                       observer_code="TEST", build_initialization=False)
        inspector.prepare_observation(**options)
        review = self.root / "observation-review.json"
        original = review.read_bytes()
        provenance = json.loads(source.read_text())
        science = [f for f in provenance["files"] if f["role"] == "science"]
        self.assertEqual(len(science), 12)
        verified = {str((dataset / f["path"]).resolve()): (f["bytes"], f["sha256"]) for f in science}
        with patch.dict(file_integrity.browser_verified, verified, clear=True), \
                patch.object(inspector, "frame_warning", wraps=inspector.frame_warning) as pixels:
            inspector.prepare_observation(**options)
            self.assertEqual(review.read_bytes(), original)
            pixels.assert_not_called()
            file_integrity.browser_verified.pop(str((dataset / science[0]["path"]).resolve()))
            science[1].pop("warning")
            science[2]["warning"] = False
            source.write_text(json.dumps(provenance))
            inspector.prepare_observation(**options)
            self.assertEqual(pixels.call_count, 3)
            self.assertEqual(review.read_bytes(), original)
            pixels.reset_mock()
            provenance["frame_checks_version"] -= 1
            source.write_text(json.dumps(provenance))
            inspector.prepare_observation(**options)
            self.assertEqual(pixels.call_count, 12)
            self.assertEqual(review.read_bytes(), original)

    def test_review_reuses_checked_pixels_and_headers_only_for_unchanged_files(self):
        from app import inspector, raw_archives
        with patch("app.lco_downloads.DownloadCache", DownloadCache), \
                patch.object(noirlab, "verify_checksums", wraps=noirlab.verify_checksums) as verify:
            checks = raw_archives.import_archive(self.root, lambda *_: None, threading.Event())
        self.assertEqual(verify.call_count, len(self.manifest["files"]))
        self.assertEqual(len(checks), 12)
        dataset = self.root / "dataset"
        options = dict(archive=dataset / noirlab.PROVENANCE, dataset=dataset, output=self.root / "output",
                       observer_code="TEST", build_initialization=False)
        expected = inspector.prepare_observation(**options)
        review = self.root / "observation-review.json"
        original = review.read_bytes()
        with patch.object(inspector, "_image_header", wraps=inspector._image_header) as read, \
                patch.object(inspector, "frame_warning", wraps=inspector.frame_warning) as pixels:
            self.assertEqual(inspector.prepare_observation(**options, raw_checks=checks), expected)
            self.assertEqual(review.read_bytes(), original)
            read.assert_not_called()
            pixels.assert_not_called()
            image = next((dataset / "science").iterdir())
            data = image.read_bytes()
            replacement = self.root / "replacement"
            replacement.write_bytes(data)
            replacement.replace(image)
            self.assertEqual(inspector.prepare_observation(**options, raw_checks=checks), expected)
            self.assertEqual(review.read_bytes(), original)
            read.assert_called_once_with(image)
            pixels.assert_called_once_with(image)
            image.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "integrity check"):
                inspector.prepare_observation(**options, raw_checks=checks)

    def test_conversion_overlaps_four_transfers_without_a_fifth_request(self):
        first = None
        four, release = threading.Event(), threading.Event()
        get, convert = FakeSession.get, noirlab._transcode_verified
        active = 0
        lock = threading.Lock()

        def transfer(session, url, **kwargs):
            nonlocal active, first
            with lock:
                if first is None:
                    first = url
                block = url != first and not release.is_set()
                if block:
                    active += 1
                    if active == 4:
                        four.set()
            if block:
                self.assertTrue(release.wait(10))
            return get(session, url, **kwargs)

        def processing(data, item, *args, **kwargs):
            if item["url"] == first:
                try:
                    self.assertTrue(four.wait(5))
                    self.assertFalse(noirlab.TRANSFERS.acquire(blocking=False))
                finally:
                    release.set()
            return convert(data, item, *args, **kwargs)

        with patch("app.archive_downloads.download_workers", return_value=4), \
                patch("app.archive_downloads.overlap_downloads", return_value=True), \
                patch.object(FakeSession, "get", transfer), patch.object(noirlab, "_transcode_verified", processing):
            self.assertIsNotNone(self.run_import().published)

    def test_slow_first_frame_does_not_delay_saving_later_frames(self):
        files = self.manifest["files"]
        saved = threading.Event()
        get, write = FakeSession.get, FakeCache.write

        def slow_first(session, url, **kwargs):
            if url == files[0]["url"]:
                self.assertTrue(saved.wait(10))
            return get(session, url, **kwargs)

        def record(cache, frame, data, digest):
            write(cache, frame, data, digest)
            if frame == files[4]:
                self.assertNotIn(files[0]["filename"], cache.written)
                self.assertIsNone(cache.published)
                saved.set()

        with patch.object(FakeSession, "get", slow_first), patch.object(FakeCache, "write", record), \
                patch("app.archive_downloads.download_workers", return_value=2), \
                patch("app.lco_resources.check_import_space") as space:
            cache = self.run_import()
        self.assertEqual([call.kwargs["downloaded"] for call in space.call_args_list], list(range(1, len(files) + 1)))
        self.assertEqual([f["id"] for f in cache.published["files"]], [f["id"] for f in files])
        self.assertCountEqual(FakeSession.requested, [f["url"] for f in files])

    def test_retry_reuses_frames_saved_beyond_a_gap(self):
        files = self.manifest["files"]
        first = files[0]["url"]
        saved = threading.Event()
        get, write = FakeSession.get, FakeCache.write

        def unavailable(session, url, **kwargs):
            if url == first:
                self.assertTrue(saved.wait(10))
                return Response(503, b"")
            return get(session, url, **kwargs)

        def record(cache, frame, data, digest):
            write(cache, frame, data, digest)
            if len(cache.written) == len(files) - 1:
                saved.set()

        with patch.object(FakeSession, "get", unavailable), patch.object(FakeCache, "write", record), \
                patch("app.archive_downloads.download_workers", return_value=2):
            with self.assertRaisesRegex(ValueError, "Verified 13 of 14"):
                self.run_import()
        self.assertIsNone(FakeCache.last.published)
        FakeCache.saved = FakeCache.last.written
        FakeSession.requested.clear()
        with patch("app.frame_checks.image_warning", return_value="new check") as inspect:
            cache = self.run_import()
        inspect.assert_called_once()
        self.assertEqual(cache.published["files"][0]["warning"], "new check")
        self.assertTrue(all(row.get("warning") != "new check" for row in cache.published["files"][1:]))
        self.assertEqual(FakeSession.requested, [first])
        self.assertEqual([f["id"] for f in cache.published["files"]], [f["id"] for f in files])

    def test_second_observation_finishes_while_first_waits_for_archive(self):
        waiting, release = threading.Event(), threading.Event()
        get = FakeSession.get

        def delay_one_request(session, url, **kwargs):
            if not waiting.is_set():
                waiting.set()
                self.assertTrue(release.wait(20))
            return get(session, url, **kwargs)

        with tempfile.TemporaryDirectory() as tmp, patch.object(FakeSession, "get", delay_one_request), \
                ThreadPoolExecutor(max_workers=2) as imports:
            second = Path(tmp)
            (second / noirlab.MANIFEST).write_text(json.dumps(self.manifest))
            first_job = imports.submit(noirlab.import_archive, self.root, lambda *_: None, threading.Event())
            try:
                self.assertTrue(waiting.wait(5))
                other = imports.submit(noirlab.import_archive, second, lambda *_: None, threading.Event())
                other.result(timeout=15)
                self.assertTrue((second / "dataset" / noirlab.PROVENANCE).is_file())
                self.assertFalse(first_job.done())
            finally:
                release.set()
            first_job.result(timeout=15)

    def test_overlapping_imports_share_only_fresh_verified_public_frames(self):
        future = Future()
        pool = noirlab_transfers.PublicTransfers()
        original = FakeSession.get
        private = self.manifest["files"][1]["url"]
        cookie = self.manifest["files"][2]["url"]
        recipient = False

        class Session(requests.sessions.Session):
            def __init__(self):
                super().__init__()
                self.trust_env = False

            def prepare_request(self, request):
                prepared = super().prepare_request(request)
                if recipient and request.url == cookie:
                    prepared.headers["Cookie"] = "id=private"
                return prepared

        def anonymous(session, url, **kwargs):
            response = original(session, url, **kwargs)
            response.request = session.prepare_request(requests.Request("GET", url))
            response.headers["Vary"] = "Accept, Cookie, origin"
            response.history = []
            if url == private:
                response.headers["Cache-Control"] = "private"
            return response

        with tempfile.TemporaryDirectory() as tmp, patch.object(Session, "get", anonymous), \
                patch("app.noirlab.requests.Session", Session), \
                patch.object(noirlab_transfers, "transfers", pool), \
                patch.object(noirlab_transfers, "available_memory", return_value=8 * 1024**3):
            other = Path(tmp)
            (other / noirlab.MANIFEST).write_text(json.dumps(self.manifest))
            pool.watch(other.name, self.manifest, future)
            first = self.run_import()
            self.assertGreater(pool.used, 0)
            FakeSession.requested.clear()
            recipient = True
            with patch.object(noirlab, "verify_checksums", wraps=noirlab.verify_checksums) as checks, \
                    self.assertLogs("uvicorn.error", level="INFO") as log:
                noirlab.import_archive(other, lambda *_: None, threading.Event())
            reused = sum(len(data) for url, data in self.bodies.items() if url not in (private, cookie))
            self.assertEqual(log.records[-1].getMessage(), f"NOIRLab reused 12 public frames ({reused} bytes)")
            self.assertEqual(checks.call_count, len(self.bodies))
            self.assertEqual(FakeSession.requested, [private, cookie])
            self.assertEqual(first.published["files"], FakeCache.last.published["files"])
            self.assertEqual(first.written, FakeCache.last.written)
            self.assertEqual(pool.used, 0)
            future.set_result(None)

    def test_completed_import_reuses_only_reverified_public_originals(self):
        cache = noirlab_transfers.PublicTransfers()
        source, recipient = Future(), Future()
        private, stale = [item["url"] for item in self.manifest["files"][:2]]
        original = FakeSession.get

        class Session(requests.sessions.Session):
            def __init__(self):
                super().__init__()
                self.trust_env = False

            def get(self, url, **kwargs):
                response = original(self, url, **kwargs)
                response.request = self.prepare_request(requests.Request("GET", url))
                response.headers["Vary"] = "Accept, Cookie, origin"
                response.history = []
                if url == private:
                    response.headers["Cache-Control"] = "private"
                return response

        with tempfile.TemporaryDirectory() as tmp, patch("app.noirlab.requests.Session", Session), \
                patch.object(noirlab_transfers, "transfers", cache), \
                patch.object(noirlab_transfers, "available_memory", return_value=8 * 1024**3):
            other = Path(tmp)
            (other / noirlab.MANIFEST).write_text(json.dumps(self.manifest))
            cache.watch(self.root.name, self.manifest, source)
            first = self.run_import()
            source.set_result(None)
            self.assertGreater(cache.used, 0)
            self.assertFalse(cache.pending)
            FakeSession.requested.clear()
            cache.watch(other.name, self.manifest, recipient)
            verify = noirlab.verify_checksums

            def stale_once(body):
                if body == self.bodies[stale] and stale not in FakeSession.requested:
                    raise noirlab.DamagedImage("old copy")
                return verify(body)

            with patch.object(noirlab, "verify_checksums", side_effect=stale_once) as checks:
                noirlab.import_archive(other, lambda *_: None, threading.Event())
            recipient.set_result(None)
            self.assertEqual(checks.call_count, len(self.bodies) + 1)
            self.assertEqual(FakeSession.requested, [private, stale])
            self.assertEqual(first.published["files"], FakeCache.last.published["files"])
            self.assertEqual(first.written, FakeCache.last.written)

    def test_small_frame_retries_a_stalled_read_with_the_full_timeout(self):
        first = self.manifest["files"][0]
        original, limits = FakeSession.get, []

        def delayed(session, url, **kwargs):
            if url == first["url"]:
                limits.append(kwargs["timeout"])
                if len(limits) == 1:
                    raise requests.ReadTimeout()
            return original(session, url, **kwargs)

        with patch.object(FakeSession, "get", delayed):
            cache = self.run_import()
        self.assertEqual(limits, [(10, 12), (10, 60)])
        self.assertIn("Retrying NOIRLab FITS 0 of 14", self.progress)
        self.assertEqual(len(cache.published["files"]), len(self.bodies))
        self.assertEqual(cache.published["files"][0]["source_sha256"], hashlib.sha256(self.bodies[first["url"]]).hexdigest())

    def test_only_first_read_of_known_camera_sizes_uses_shorter_timeout(self):
        mib = 1024**2
        for size, initial in ((None, 60), (0, 60), (2 * mib, 12), (2 * mib + 1, 30),
                              (11 * mib, 30), (24 * mib, 30), (24 * mib + 1, 60)):
            manifest = copy.deepcopy(self.manifest)
            manifest["files"][0]["bytes_expected"] = size
            (self.root / noirlab.MANIFEST).write_text(json.dumps(manifest))
            with patch.object(FakeSession, "get", side_effect=requests.ReadTimeout()) as get:
                with self.assertRaisesRegex(ValueError, "Verified 0 of 14 frames"):
                    self.run_import()
            expected = [(10, initial)] + [(10, 60)] * (noirlab.DOWNLOAD_ATTEMPTS - 1)
            self.assertEqual([call.kwargs["timeout"] for call in get.call_args_list], expected, size)
            self.assertFalse((self.root / "dataset").exists())

    def test_temporary_failures_are_retried(self):
        url = self.manifest["files"][3]["url"]
        FakeSession.responses[url] = [(503, b""), (429, b""), (200, self.bodies[url])]
        cache = self.run_import()
        self.assertEqual(FakeSession.requested.count(url), 3)
        self.assertIsNotNone(cache.published)
        self.assertIn("Retrying NOIRLab FITS 3 of 14", self.progress)

    def test_damaged_downloads_are_retried_then_refused(self):
        url = self.manifest["files"][0]["url"]
        broken = self.bodies[url][:-6000]
        FakeSession.responses[url] = [(200, broken), (200, self.bodies[url])]
        self.assertIsNotNone(self.run_import().published)
        self.tearDown()
        self.setUp()
        FakeSession.responses[url] = [(200, broken)]
        with self.assertRaises(noirlab.DamagedImage):
            self.run_import()

    def damaged(self, url):
        """same bytes with undecodable compressed rows"""
        data = bytearray(self.bodies[url])
        with fits.open(io.BytesIO(bytes(data)), disable_image_compression=True) as hdus:
            heap = hdus[1]._data_offset + hdus[1]._theap
        data[heap + 2000:heap + 400000] = bytes(398000)
        #no fits checksums to catch it
        for card in (b"CHECKSUM=", b"DATASUM ="):
            while (start := data.find(card)) >= 0:
                data[start:start + 80] = b" " * 80
        return bytes(data)

    def test_archive_damaged_science_frames_are_left_out_and_recorded(self):
        files = self.manifest["files"]
        url = files[5]["url"]
        damaged = self.damaged(url)
        self.assertEqual(len(damaged), len(self.bodies[url]))
        with self.assertRaises(noirlab.DamagedImage):
            noirlab.transcode(damaged, files[5])
        FakeSession.responses[url] = [(200, damaged)]
        cache = self.run_import()
        #identical downloads show archive damage
        self.assertEqual(FakeSession.requested.count(url), 2)
        self.assertNotIn(files[5]["filename"], cache.written)
        self.assertEqual(len(cache.published["files"]), len(files) - 1)
        self.assertEqual([entry["id"] for entry in cache.published["damaged"]], [files[5]["id"]])
        self.assertEqual(cache.published["damaged"][0]["source_sha256"], hashlib.sha256(damaged).hexdigest())
        stored = json.loads((self.root / noirlab.MANIFEST).read_text())
        self.assertEqual([item["id"] for item in stored["files"]], [item["id"] for item in files if item["id"] != files[5]["id"]])
        self.assertEqual(stored["id"], self.manifest["id"])
        self.assertEqual(noirlab.check_manifest(stored), stored["files"])

    def test_a_transfer_fault_is_not_mistaken_for_archive_damage(self):
        url = self.manifest["files"][5]["url"]
        FakeSession.responses[url] = [(200, self.damaged(url)), (200, self.bodies[url])]
        cache = self.run_import()
        self.assertEqual(len(cache.published["files"]), len(self.manifest["files"]))
        self.assertNotIn("damaged", cache.published)

    def test_damaged_calibration_or_too_many_damaged_frames_stop_the_import(self):
        flat = next(item for item in self.manifest["files"] if item["role"] == "flat")["url"]
        FakeSession.responses[flat] = [(200, self.damaged(flat))]
        with self.assertRaisesRegex(ValueError, "calibration frame for this night is damaged"):
            self.run_import()
        self.tearDown()
        self.setUp()
        #one damaged frame allowed second stops import
        for item in self.manifest["files"][:2]:
            FakeSession.responses[item["url"]] = [(200, self.damaged(item["url"]))]
        with self.assertRaisesRegex(ValueError, "more than one in ten frames"):
            self.run_import()
        self.assertFalse((self.root / "dataset").exists())

    def with_flats(self, levels):
        """manifest with extra flats at levels"""
        manifest, self.bodies = copy.deepcopy(self.manifest), dict(self.bodies)
        for index, level in enumerate(levels):
            data, _, merged = synthetic("ct09m-roi1024", "flat", seed=60 + index, level=level)
            item = {**file_entry(merged, "flat", md5=hashlib.md5(b"f%d" % index).hexdigest()), "bytes_expected": len(data)}
            manifest["files"].append(item)
            FakeSession.responses[item["url"]] = [(200, data)]
            self.bodies[item["url"]] = data
        (self.root / noirlab.MANIFEST).write_text(json.dumps(manifest))
        return manifest

    def test_bad_flat_majority_stops_before_transferring_the_whole_night(self):
        manifest = self.with_flats([60000, 60000])
        with self.assertRaisesRegex(ValueError, "saturated or underexposed"):
            self.run_import()
        science = {item["url"] for item in manifest["files"] if item["role"] == "science"}
        self.assertEqual(len(science.intersection(FakeSession.requested)), noirlab.TRANSFER_LIMIT)
        self.assertIsNone(FakeCache.last.published)
        self.assertEqual(json.loads((self.root / noirlab.MANIFEST).read_text()), manifest)

    def test_one_bad_calibration_frame_is_left_out(self):
        manifest = self.with_flats([None, None, 60000])
        bright = manifest["files"][-1]
        damaged = manifest["files"][-2]
        FakeSession.responses[damaged["url"]] = [(200, self.damaged(damaged["url"]))]
        cache = self.run_import()
        self.assertEqual(len(cache.published["files"]), len(manifest["files"]) - 2)
        self.assertNotIn(bright["filename"], cache.written)
        self.assertEqual({entry["id"]: entry["reason"] for entry in cache.published["unusable"]},
                         {damaged["id"]: noirlab.CALIBRATION_DAMAGED,
                          bright["id"]: "A NOIRLab flat frame is saturated or underexposed. Choose another night."})
        self.assertNotIn("damaged", cache.published)
        stored = json.loads((self.root / noirlab.MANIFEST).read_text())
        self.assertNotIn(bright["id"], {item["id"] for item in stored["files"]})
        self.assertEqual(noirlab.check_manifest(stored), stored["files"])

    def test_mostly_bad_flats_stop_the_import(self):
        self.with_flats([60000, 100])
        with self.assertRaisesRegex(ValueError, "saturated or underexposed"):
            self.run_import()
        self.assertIsNone(FakeCache.last.published)

    def test_files_of_another_size_are_retried_then_refused(self):
        item = self.manifest["files"][4]
        manifest = copy.deepcopy(self.manifest)
        manifest["files"][4]["bytes_expected"] = item["bytes_expected"] + 2880
        (self.root / noirlab.MANIFEST).write_text(json.dumps(manifest))
        with self.assertRaisesRegex(noirlab.DamagedImage, "incomplete"):
            self.run_import()
        self.assertEqual(FakeSession.requested.count(item["url"]), noirlab.DOWNLOAD_ATTEMPTS)

    def test_persistent_outage_keeps_completed_frames(self):
        url = self.manifest["files"][2]["url"]
        FakeSession.responses[url] = [(502, b"")]
        with self.assertRaisesRegex(ValueError, r"Verified 2 of 14 frames\. Retry; completed frames are saved\."):
            self.run_import()
        self.assertEqual(FakeSession.requested.count(url), noirlab.DOWNLOAD_ATTEMPTS)
        self.assertEqual(len(FakeCache.last.written), 2)
        self.assertIsNone(FakeCache.last.published)

    def test_embargoed_and_missing_files_stop_the_import(self):
        url = self.manifest["files"][1]["url"]
        FakeSession.responses[url] = [(403, b"")]
        with self.assertRaisesRegex(ValueError, "^This NOIRLab file is not public yet.$"):
            self.run_import()
        self.assertEqual(FakeSession.requested.count(url), 1)
        FakeSession.responses[url] = [(404, b"")]
        with self.assertRaisesRegex(ValueError, "no longer serves"):
            self.run_import()
        FakeSession.responses[url] = [(401, b"")]
        with self.assertRaisesRegex(ValueError, "refused"):
            self.run_import()

    def test_saved_frames_are_reused_without_downloading(self):
        first = self.manifest["files"][0]
        stored, _ = noirlab.transcode(self.bodies[first["url"]], first, target="wasp19b", layout="ct09m-roi1024")
        FakeCache.saved = {first["filename"]: stored}
        checks = noirlab.import_archive(self.root, lambda _, message: self.progress.append(message), threading.Event())
        cache = FakeCache.last
        self.assertEqual(checks[first["filename"]][0]["NLMD5"], first["id"])
        self.assertNotIn(first["url"], FakeSession.requested)
        self.assertNotIn(first["filename"], cache.written)
        record = cache.published["files"][0]
        self.assertEqual(record["source_sha256"], hashlib.sha256(self.bodies[first["url"]]).hexdigest())
        self.assertIn("Checking saved NOIRLab FITS 1 of 14", self.progress)
        self.tearDown()
        self.setUp()
        FakeCache.saved = {first["filename"]: noirlab.transcode(self.bodies[self.manifest["files"][1]["url"]], self.manifest["files"][1])[0]}
        with self.assertRaisesRegex(ValueError, "Saved NOIRLab frames differ"):
            self.run_import()

    def test_restore_retains_the_original_rice_tile_size(self):
        frame = self.manifest["files"][0]
        legacy = self.run_import().written[frame["filename"]]
        with fits.open(io.BytesIO(legacy)) as hdus:
            self.assertEqual(hdus[1].tile_shape, (1, 1024))
            original, header = hdus[1].data.copy(), hdus[1].header.copy()
        self.tearDown()
        self.setUp()
        updated = {**self.manifest, "rice_tile_rows": noirlab.RICE_TILE_ROWS}
        (self.root / noirlab.MANIFEST).write_text(json.dumps(updated))
        grouped = self.run_import().written[frame["filename"]]
        with fits.open(io.BytesIO(grouped)) as hdus:
            self.assertEqual(hdus[1].tile_shape, (noirlab.RICE_TILE_ROWS, 1024))
            np.testing.assert_array_equal(hdus[1].data, original)
            self.assertEqual(hdus[1].header.tostring(), header.tostring())
        with self.assertRaisesRegex(ValueError, "compression layout"):
            noirlab.check_manifest({**updated, "rice_tile_rows": 10000000})

    def test_cancellation_stops_before_publication(self):
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(ReductionCancelled):
            self.run_import(cancelled)
        self.assertFalse((self.root / "dataset").exists())

    def test_tampered_manifests_are_refused(self):
        for change in (lambda m: m["files"][0].update(url="https://example.org/x"),
                       lambda m: m["files"][0].update(filename="noirlab-" + "0" * 32 + ".fits.fz"),
                       lambda m: m.update(id="0" * 64),
                       lambda m: m.update(files=[item for item in m["files"] if item["role"] != "flat"]),
                       lambda m: m.update(files=m["files"][:9] + m["files"][12:]),
                       lambda m: m.update(layout="ct09m-quad"),
                       lambda m: m["files"][13].update(role="dark-flat")):
            manifest = copy.deepcopy(self.manifest)
            change(manifest)
            (self.root / noirlab.MANIFEST).write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                self.run_import()
        self.assertEqual(FakeSession.requested, [])

    def test_mixed_detector_configurations_are_refused(self):
        url = self.manifest["files"][5]["url"]
        item = self.manifest["files"][5]
        data, _, merged = synthetic("y4kcam-2x2", changes={"DATE-OBS": item["observed_at"][:-1], "EXPTIME": item["exposure"],
                                                           "OBJECT": "wasp19b", "FILTERID": "R"})
        FakeSession.responses[url] = [(200, data)]
        manifest = copy.deepcopy(self.manifest)
        manifest["files"][5]["bytes_expected"] = len(data)
        (self.root / noirlab.MANIFEST).write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "mixes detector configurations"):
            self.run_import()


if __name__ == "__main__":
    unittest.main()
