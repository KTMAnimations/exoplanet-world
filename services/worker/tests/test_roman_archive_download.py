"""Download limits, object-store redirects and crash-safe transfer behavior."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests

from app.roman import mast_http
from app.roman.archive import (
    ArchiveError,
    Product,
    RevisionChanged,
    download,
    download_receipt,
)

ASDF = b"#ASDF 1.0\n0123456789"
PARQUET = b"PAR1...footer" + (6).to_bytes(4, "little") + b"PAR1"
VISIT = "0105402002001002003"
DATASET = f"r{VISIT}_0001_wfi06_f146"


def product(catalog=False):
    filename = DATASET + ("_cat.parquet" if catalog else "_cal.asdf")
    return Product(
        program=1054,
        visit_id=VISIT,
        dataset=DATASET,
        detector="WFI06",
        band="F146",
        filename=filename,
        uri="mast:ROMAN/product/" + filename,
        size=len(PARQUET if catalog else ASDF),
        start_utc="2026-09-29T20:13:59.837000Z",
        end_utc="2026-09-29T20:15:09.412000Z",
        exposure_s=66.41188,
        ra=268.311,
        dec=-29.275,
        calibration="1.2.0",
        crds_context="roman_0104.pmap",
        filedate="2026-12-04T14:12:45.341000Z",
        archive_id="10993163",
        kind="catalog" if catalog else "image",
    )


def response(body=ASDF, status=200, tag='"etag-1"', **headers):
    result = requests.Response()
    result.status_code = status
    if tag:
        result.headers["ETag"] = tag
    result.headers.update(headers)
    result._content = body
    result._content_consumed = True
    return result


class TestArchiveDownload(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = MagicMock()
        self.client.__enter__.return_value = self.client
        self.enterContext(patch.object(mast_http, "session", return_value=self.client))
        self.enterContext(patch.object(mast_http, "_pause"))
        self.p = product()
        self.url = (
            "https://stpubdata.s3.us-east-1.amazonaws.com:443/roman/public/1054/L2/"
            + self.p.filename
            + "?secret=do-not-store"
        )

    def fetch(self, **kwargs):
        return download(self.p, self.root, **kwargs)

    def test_campaign_can_limit_product_retries(self):
        for attempts in (True, 0, 5, 2.0):
            with self.subTest(attempts=attempts), self.assertRaises(ValueError):
                self.fetch(attempts=attempts)
        self.client.get.assert_not_called()
        self.client.get.side_effect = [response(status=503), response()]
        with self.assertRaisesRegex(ArchiveError, "after one attempt"):
            self.fetch(attempts=1)
        self.assertEqual(self.client.get.call_count, 1)
        self.assertEqual(self.fetch(attempts=1).read_bytes(), ASDF)

    def test_exact_signed_redirect_receipt_and_verified_local_cache(self):
        self.client.get.side_effect = [
            response(b"", 307, Location=self.url),
            response(**{"Content-Length": str(len(ASDF))}),
        ]
        first = self.fetch()
        self.assertEqual(self.fetch(), first)
        self.assertEqual(self.client.get.call_count, 2)
        call, redirected = self.client.get.call_args_list
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertFalse(redirected.kwargs["allow_redirects"])
        self.assertEqual(redirected.args, (self.url,))
        self.assertEqual(first.read_bytes(), ASDF)
        info = download_receipt(first)
        self.assertEqual(info["product"], self.p.to_dict())
        self.assertEqual(info["sha256"], hashlib.sha256(ASDF).hexdigest())
        self.assertEqual(info["size"], len(ASDF))
        self.assertNotIn("do-not-store", json.dumps(info))

    def test_bound_before_request_and_on_stream(self):
        with self.assertRaises(ValueError):
            self.fetch(max_bytes=len(ASDF) - 1)
        self.client.get.assert_not_called()
        for result in [
            response(body=ASDF + b"x"),
            response(**{"Content-Length": str(len(ASDF) + 1)}),
            response(body=b"<html>".ljust(len(ASDF))),
            response(**{"Content-Encoding": "gzip"}),
            response(**{"x-amz-checksum-sha256": "not_sha256"}),
        ]:
            self.client.get.return_value = result
            with self.assertRaises(ArchiveError):
                self.fetch()
            self.assertFalse(list(self.root.rglob("*.asdf")))
            self.assertFalse(list(self.root.rglob("*.part")))

    def test_restricted_redirect_targets_and_no_redirect_chain(self):
        for location in [
            self.url.replace("https:", "http:"),
            self.url.replace(":443", ":8443"),
            self.url.replace("1054", "1055"),
            self.url.replace("/L2/", "/L4/"),
            self.url.replace("amazonaws.com", "amazonaws.com.example.org"),
            self.url.replace("stpubdata.", "name@stpubdata."),
            "https://example.org/" + self.p.filename,
            "file:///tmp/anything",
        ]:
            self.client.get.reset_mock()
            self.client.get.return_value = response(b"", 307, Location=location)
            with (
                self.subTest(location=location),
                self.assertRaises(ArchiveError) as error,
            ):
                self.fetch()
            self.assertNotIn("do-not-store", str(error.exception))
            self.assertEqual(self.client.get.call_count, 1)
        self.client.get.side_effect = [response(b"", 307, Location=self.url)] * 2
        with self.assertRaisesRegex(ArchiveError, "HTTP 307"):
            self.fetch()

    def test_catalog_requires_parquet_footer_and_public_level_four(self):
        self.p = product(catalog=True)
        url = f"https://stpubdata.s3.us-east-1.amazonaws.com/roman/public/1054/L4/{self.p.filename}"
        self.client.get.side_effect = [
            response(PARQUET[:-1] + b"x"),
            response(b"", 307, Location=url),
            response(PARQUET),
        ]
        with self.assertRaisesRegex(ArchiveError, "format"):
            self.fetch()
        self.assertEqual(self.fetch().read_bytes(), PARQUET)

    def test_local_corruption_is_repaired_and_remote_change_gets_new_path(self):
        updated = ASDF[:-1] + b"x"
        self.client.get.side_effect = [
            response(),
            response(),
            response(b"", 304),
            response(updated, tag='"new"'),
        ]
        first = self.fetch()
        first.write_bytes(ASDF[:-1] + b"!")
        self.assertEqual(self.fetch().read_bytes(), ASDF)
        self.assertEqual(first, self.fetch(refresh=True))
        self.assertEqual(
            self.client.get.call_args.kwargs["headers"]["If-None-Match"], '"etag-1"'
        )
        second = self.fetch(refresh=True)
        self.assertNotEqual(second, first)
        self.assertEqual(second.read_bytes(), updated)
        self.assertEqual(first.read_bytes(), ASDF)
        self.assertEqual(second, self.fetch())
        self.assertEqual(self.client.get.call_count, 4)

    def test_new_crds_context_does_not_reuse_old_cache(self):
        self.client.get.side_effect = [response(), response()]
        first = self.fetch()
        self.p = replace(self.p, crds_context="roman_0105.pmap")
        self.assertNotEqual(self.fetch(), first)
        self.assertEqual(self.client.get.call_count, 2)

    def test_partial_transfer_resumes_only_with_exact_range_and_strong_validator(self):
        self.client.get.side_effect = [
            response(ASDF[:8]),
            response(
                ASDF[8:],
                206,
                **{"Content-Range": f"bytes 8-{len(ASDF) - 1}/{len(ASDF)}"},
            ),
        ]
        self.assertEqual(self.fetch().read_bytes(), ASDF)
        self.assertEqual(
            self.client.get.call_args.kwargs["headers"],
            {
                "Range": "bytes=8-",
                "If-Range": '"etag-1"',
            },
        )
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_stale_or_mismatched_206_restarts_whole_file(self):
        for bad in [
            response(ASDF[8:], 206, tag='"changed"'),
            response(
                ASDF[8:],
                206,
                **{"Content-Range": f"bytes 4-{len(ASDF) - 1}/{len(ASDF)}"},
            ),
            response(ASDF[8:], 416),
        ]:
            self.client.get.side_effect = [response(ASDF[:8]), bad, response()]
            self.p = replace(self.p, archive_id=str(int(self.p.archive_id) + 1))
            self.assertEqual(self.fetch().read_bytes(), ASDF)
            self.assertEqual(self.client.get.call_args.kwargs["headers"], {})

    def test_full_response_to_range_replaces_prefix(self):
        self.client.get.side_effect = [response(b"oldbytes"), response(tag='"updated"')]
        self.assertEqual(self.fetch().read_bytes(), ASDF)
        self.assertIn("Range", self.client.get.call_args.kwargs["headers"])

    def test_cancellation_leaves_a_verified_prefix_and_tampering_discards_it(self):
        def chunks(_):
            yield ASDF[:8]
            raise InterruptedError("cancelled")

        interrupted = response()
        interrupted.iter_content = chunks
        self.client.get.side_effect = [interrupted, response()]
        with self.assertRaises(InterruptedError):
            self.fetch()
        [part] = self.root.rglob("data.part")
        self.assertEqual(part.read_bytes(), ASDF[:8])
        part.write_bytes(b"badbytes")
        self.assertEqual(self.fetch().read_bytes(), ASDF)
        self.assertEqual(self.client.get.call_args.kwargs["headers"], {})

    def test_weak_validator_forces_full_retry(self):
        self.client.get.side_effect = [response(ASDF[:8], tag='W/"weak"'), response()]
        self.assertEqual(self.fetch().read_bytes(), ASDF)
        self.assertEqual(self.client.get.call_args.kwargs["headers"], {})

    def test_transport_failure_hides_temporary_credentials(self):
        self.client.get.side_effect = requests.ConnectionError(self.url)
        with self.assertRaises(ArchiveError) as error:
            self.fetch()
        self.assertNotIn("do-not-store", str(error.exception))
        self.assertEqual(self.client.get.call_count, 4)

    def test_lost_or_replaced_public_product_requires_fresh_discovery(self):
        for reply in [
            response(b"", 404),
            response(b"", 410),
            response(**{"Content-Length": str(len(ASDF) + 1)}),
            response(body=ASDF + b"!"),
            response(ASDF[8:], 206, **{"Content-Range": "bytes 8-24/25"}),
            response(b"", 416, **{"Content-Range": "bytes */25"}),
        ]:
            self.client.get.side_effect = [response(ASDF[:8]), reply]
            with (
                self.subTest(status=reply.status_code),
                self.assertRaises(RevisionChanged),
            ):
                self.fetch()
            self.assertFalse(list(self.root.rglob("data.part")))
            self.assertFalse(list(self.root.rglob("resume.json")))
            self.assertFalse(list(self.root.rglob("*.asdf")))

    def test_archive_failures_do_not_imply_a_different_revision(self):
        for reply in [
            response(b"", 403),
            response(**{"Content-Length": "invalid"}),
            response(**{"Content-Encoding": "gzip", "Content-Length": "1"}),
            response(body=b"!" * len(ASDF)),
        ]:
            self.client.get.side_effect = [reply]
            with (
                self.subTest(status=reply.status_code),
                self.assertRaises(ArchiveError) as error,
            ):
                self.fetch()
            self.assertNotIsInstance(error.exception, RevisionChanged)

    def test_two_simultaneous_requests_share_one_verified_download(self):
        self.client.get.side_effect = [response()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests_sent = [pool.submit(self.fetch) for _ in range(2)]
            first, second = [f.result(timeout=3) for f in requests_sent]
        self.assertEqual(first, second)
        self.assertEqual(self.client.get.call_count, 1)

    def test_offline_missing_or_damaged_file_never_opens_network_session(self):
        with self.assertRaisesRegex(ArchiveError, "offline product"):
            self.fetch(offline=True)
        mast_http.session.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])
        self.client.get.return_value = response()
        first = self.fetch()
        mast_http.session.reset_mock()
        self.assertEqual(self.fetch(offline=True), first)
        first.write_bytes(ASDF[:-1] + b"!")
        with self.assertRaisesRegex(ArchiveError, "offline product"):
            self.fetch(offline=True)
        mast_http.session.assert_not_called()

    def test_offline_can_pin_an_old_revision_after_reprocessing(self):
        self.client.get.side_effect = [
            response(),
            response(ASDF[:-1] + b"x", tag='"new"'),
        ]
        original = self.fetch()
        latest = self.fetch(refresh=True)
        digest = download_receipt(original)["sha256"]
        self.assertEqual(self.fetch(offline=True), latest)
        self.assertEqual(self.fetch(offline=True, expected_sha256=digest), original)
        self.assertEqual(self.fetch(expected_sha256=digest), original)
        self.assertEqual(self.fetch(offline=True), latest)

    def test_unexpected_remote_bytes_do_not_replace_cache_or_frozen_digest(self):
        self.client.get.side_effect = [
            response(),
            response(ASDF[:-1] + b"x", tag='"new"'),
        ]
        original = self.fetch()
        digest = download_receipt(original)["sha256"]
        with self.assertRaisesRegex(RevisionChanged, "SHA-256"):
            self.fetch(refresh=True, expected_sha256=digest)
        self.assertEqual(self.fetch(offline=True), original)
        self.assertEqual(len(list(self.root.rglob("*.asdf"))), 1)

    def test_invalid_offline_and_digest_options(self):
        for kwargs in [
            {"offline": True, "refresh": True},
            {"offline": "false"},
            {"expected_sha256": "../"},
            {"expected_sha256": 0},
            {"expected_sha256": "0" * 65},
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.fetch(**kwargs)
        self.client.get.assert_not_called()
