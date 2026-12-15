import asyncio
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import AsyncMock, patch

from playwright.async_api import async_playwright

from app.automation import SubmissionError
from app.models import SubmissionStatus
from app.receipts import SearchUnavailable, archive_matches, find_matching_record, search_dates

REPORT = b'#TYPE=EXOPLANET\n#OBSCODE=TEST\n#STAR_NAME=K2-31\n#DATE_TYPE=BJD_TDB\n2459377.80506535,1.0,0.001\n'


def bundle(report, name='0018650/AAVSO_K2-31.txt'):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, report)
        archive.writestr('0018650/Dmag.txt', REPORT)
    return output.getvalue()


class ArchiveTests(unittest.TestCase):
    def test_search_dates_cover_observing_midnight_without_filtering_planet_aliases(self):
        self.assertEqual(search_dates(REPORT.decode()), ('2021-06-11', '2021-06-13'))
        self.assertEqual(search_dates(REPORT.decode() + '2459378.7,1,0.1\n'), ('2021-06-11', '2021-06-14'))
        for content in ('#DATE_TYPE=JD_UTC\n2459377.8,1,0.1', '#DATE_TYPE=BJD_TDB\nnan,1,0.1'):
            self.assertEqual(search_dates(content), ('', ''))

    def test_unreadable_archives_cannot_establish_that_no_duplicate_exists(self):
        for content in (b'not a zip', bundle(REPORT, 'Rnflux.txt'), bundle(b'a' * (8 * 1024 * 1024 + 1))):
            with self.assertRaises(SubmissionError) as error:
                archive_matches(content, REPORT, require_readable=True)
            self.assertEqual(error.exception.status, SubmissionStatus.UNCERTAIN)

    def test_original_report_must_match_every_header_and_measurement(self):
        self.assertTrue(archive_matches(bundle(REPORT), REPORT))
        self.assertTrue(archive_matches(bundle(b'\xef\xbb\xbf' + REPORT.replace(b'\n', b'\r\n'), '0018650\\0018650_AAVSO_K2-31.txt'), REPORT))
        for old in (REPORT.replace(b'TEST', b'OTHER'), REPORT.replace(b'2459377', b'2459376'), REPORT.replace(b'1.0', b'0.9')):
            self.assertFalse(archive_matches(bundle(old), REPORT))
        self.assertFalse(archive_matches(bundle(REPORT, '0018650/Rnflux.txt'), REPORT), 'Derived time series cannot substitute for the original report')
        self.assertFalse(archive_matches(b'not a zip', REPORT))

    def test_expansion_limit_is_checked_before_reading_the_report(self):
        self.assertFalse(archive_matches(bundle(b'a' * (8 * 1024 * 1024 + 1)), REPORT))


class ReceiptBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch()
        self.context = await self.browser.new_context()
        self.page = await self.context.new_page()
        self.directory = tempfile.TemporaryDirectory()
        self.report = Path(self.directory.name) / 'AAVSO_K2-31.txt'
        self.report.write_bytes(REPORT)
        self.urls = []
        self.records = {'18649': REPORT.replace(b'2459377', b'2459376'), '18650': REPORT}
        self.download_statuses = []
        self.attachment_override = None
        await self.context.route('**/*', self.search)
        # Browser-context API calls don't go through Playwright routes. Mock
        # only the attachment transport; the search DOM/navigation is real.
        async def download(url, **kwargs):
            self.urls.append(url)
            path = urlparse(url).path
            record = path.rstrip('/').split('/')[-1]
            response = AsyncMock()
            # Exosite's displayed download links omit the trailing slash, but
            # Django redirects those URLs before serving the original ZIP.
            response.status = self.download_statuses.pop(0) if self.download_statuses else 200 if path.endswith('/') else 301
            response.ok = response.status == 200
            response.headers = {'content-type': 'application/zip'} if response.ok else {'location': path + '/'}
            response.body.return_value = (self.attachment_override if self.attachment_override is not None else bundle(self.records[record])) if response.ok else b''
            return response
        self.download = AsyncMock(side_effect=download)
        self.patch = patch.object(self.context.request, 'get', self.download)
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()
        await self.context.close()
        await self.browser.close()
        await self.pw.stop()
        self.directory.cleanup()

    async def search(self, route):
        self.urls.append(route.request.url)
        second = 'page=2' in route.request.url
        record = '18650' if second else '18649'
        next_link = '' if second else '<a rel="next" href="?page=2">Next</a>'
        await route.fulfill(content_type='text/html', body=f'<form><input name="obscode"><input name="start_date"></form><table><tr><td>K2-31 b, TEST, 2021-06-12</td><td><a href="d/{record}">Download</a></td></tr></table>{next_link}')

    async def test_same_planet_older_report_is_skipped_and_matching_page_is_found(self):
        receipt = await find_matching_record(self.page, self.report, 'TEST')
        self.assertEqual(receipt, 'https://apps.aavso.org/exosite/g/18650')
        self.assertTrue(all('obscode=TEST' in url and 'star_name=&' in url for url in self.urls if '/exosite/?' in url))
        for url in self.urls:
            if '/exosite/?' in url:
                params = parse_qs(urlparse(url).query)
                self.assertEqual(params['start_date'], ['2021-06-11'])
                self.assertEqual(params['end_date'], ['2021-06-13'])
        self.assertEqual([call.args[0] for call in self.download.await_args_list], [
            'https://apps.aavso.org/exosite/d/18649/',
            'https://apps.aavso.org/exosite/d/18650/',
        ])

    async def test_no_matching_report_does_not_confirm_or_upload(self):
        self.records['18650'] = REPORT.replace(b'1.0', b'0.98')
        self.assertIsNone(await find_matching_record(self.page, self.report, 'TEST'))
        self.assertEqual(self.download.await_count, 2)

    async def test_only_completed_empty_search_for_this_observer_allows_submission(self):
        form = '<input name="obscode" value="TEST"><input name="start_date">'
        empty = '<p>No results were found.</p>'
        for html in [form, form + '<p>Search failed</p>', form.replace('TEST', 'OTHER') + empty, form + empty]:
            async def listing(route):
                await route.fulfill(content_type='text/html', body=html)
            await self.page.route('**/*', listing)
            if html == form + empty:
                self.assertIsNone(await find_matching_record(self.page, self.report, 'TEST'))
            else:
                with self.assertRaises(SubmissionError):
                    await find_matching_record(self.page, self.report, 'TEST')
            await self.page.unroute('**/*', listing)
        self.download.assert_not_awaited()

    async def test_script_only_next_page_finds_the_matching_report_before_a_retry(self):
        async def listing(route):
            page = int(parse_qs(urlparse(route.request.url).query).get("page", ["1"])[0])
            await route.fulfill(content_type="text/html", body=(
                '<input name="obscode" value="TEST"><input name="start_date">'
                f'<a href="d/{18648 + page}">Download</a><p>Page {page} of 2</p>'))
        await self.page.route("**/*", listing)
        receipt = await find_matching_record(self.page, self.report, "TEST")
        self.assertEqual(receipt, "https://apps.aavso.org/exosite/g/18650")
        self.assertEqual(self.download.await_count, 2)

    async def test_new_link_is_checked_first_and_old_links_are_still_verified(self):
        listed = ["18649"]
        async def listing(route):
            form = '<form><input name="obscode"><input name="start_date"></form>'
            links = "".join(f'<a href="d/{record}">Download</a>' for record in listed)
            await route.fulfill(content_type="text/html", body=form + links)
        await self.page.route("**/*", listing)
        checked = set()
        self.assertIsNone(await find_matching_record(self.page, self.report, "TEST", checked=checked))
        self.assertEqual(checked, {"18649"})
        listed.append("18650")
        receipt = await find_matching_record(self.page, self.report, "TEST", checked=checked)
        self.assertTrue(receipt.endswith("/18650"))
        self.assertEqual(self.download.await_count, 2, "Only the newly listed ZIP was needed for confirmation")
        # If no new record matches, a previously different report may now match.
        self.records["18649"], self.records["18650"] = self.records["18650"], self.records["18649"]
        receipt = await find_matching_record(self.page, self.report, "TEST", checked=checked)
        self.assertTrue(receipt.endswith("/18649"))
        self.assertEqual(self.download.await_count, 4)

    async def test_other_observer_report_is_rejected_before_navigation(self):
        self.assertIsNone(await find_matching_record(self.page, self.report, 'OTHER'))
        self.assertEqual(self.urls, [])

    async def test_priority_does_not_move_a_new_item_past_the_search_limit(self):
        async def listing(route):
            await route.fulfill(content_type="text/html", body=(
                '<form><input name="obscode"><input name="start_date"></form>'
                '<a href="d/18649">Old</a><a href="d/18650">New</a>'))
        await self.page.route("**/*", listing)
        with patch("app.receipts.MAX_RECORDS", 1), self.assertRaises(SubmissionError) as error:
            await find_matching_record(self.page, self.report, "TEST", checked={"18649"})
        self.assertEqual(error.exception.status, SubmissionStatus.UNCERTAIN)
        self.download.assert_awaited_once()
        self.assertTrue(self.download.await_args.args[0].endswith("/18649/"))

    async def test_bounded_or_cyclic_search_never_means_no_duplicate(self):
        self.records['18650'] = self.records['18649']
        for cap in ('MAX_PAGES', 'MAX_RECORDS'):
            with patch('app.receipts.' + cap, 1), self.assertRaises(SubmissionError) as error:
                await find_matching_record(self.page, self.report, 'TEST')
            self.assertEqual(error.exception.status, SubmissionStatus.UNCERTAIN)

    async def test_unreadable_attachment_and_maintenance_page_are_not_empty_searches(self):
        self.attachment_override = b'<html>temporarily unavailable</html>'
        with self.assertRaises(SubmissionError):
            await find_matching_record(self.page, self.report, 'TEST')
        await self.context.unroute('**/*')
        await self.context.route('**/*', lambda route: route.fulfill(content_type='text/html', body='<h1>Maintenance</h1>'))
        count = self.download.await_count
        with self.assertRaises(SearchUnavailable):
            await find_matching_record(self.page, self.report, 'TEST')
        self.assertEqual(self.download.await_count, count)

    async def test_transient_download_failures_recover_without_replaying_any_upload(self):
        self.download_statuses = [503, 429, 200]
        with patch('app.receipts.asyncio.sleep', new=AsyncMock()):
            self.assertEqual(await find_matching_record(self.page, self.report, 'TEST'), 'https://apps.aavso.org/exosite/g/18650')
        self.assertEqual(self.download.await_count, 4)

    async def test_persistent_download_failure_is_uncertain_not_absent(self):
        self.download_statuses = [503] * 3
        with patch('app.receipts.asyncio.sleep', new=AsyncMock()), self.assertRaises(SubmissionError) as error:
            await find_matching_record(self.page, self.report, 'TEST')
        self.assertEqual(error.exception.status, SubmissionStatus.UNCERTAIN)
        self.assertEqual(self.download.await_count, 3)

    async def test_search_outage_retries_before_checking_the_real_results(self):
        from app.automation import goto_aavso
        attempts = []
        async def navigate(page, url, **kwargs):
            attempts.append(url)
            if len(attempts) == 1:
                response = AsyncMock()
                response.ok, response.status, response.headers = False, 503, {}
                return response
            return await goto_aavso(page, url, **kwargs)
        with patch('app.receipts.goto_aavso', side_effect=navigate), patch('app.receipts.asyncio.sleep', new=AsyncMock()):
            self.assertEqual(await find_matching_record(self.page, self.report, 'TEST'), 'https://apps.aavso.org/exosite/g/18650')
        self.assertEqual(len(attempts), 3)

    async def test_search_timeouts_retry_the_same_get_once_and_do_not_imply_absence(self):
        from playwright.async_api import TimeoutError as PlaywrightTimeout
        navigate = AsyncMock(side_effect=PlaywrightTimeout("Timed out"))
        sleep = AsyncMock()
        updates = []
        with patch("app.receipts.goto_aavso", new=navigate), patch("app.receipts.asyncio", sleep=sleep):
            with self.assertRaises(SearchUnavailable) as failure:
                await find_matching_record(self.page, self.report, "TEST", lambda _, text: updates.append(text))
        self.assertEqual(failure.exception.status, SubmissionStatus.UNCERTAIN)
        self.assertEqual([call.kwargs["timeout"] for call in navigate.await_args_list], [3000, 5000])
        self.assertEqual(navigate.await_args_list[0].args, navigate.await_args_list[1].args)
        sleep.assert_awaited_once_with(0.5)
        self.assertEqual(updates[-1], "Retrying AAVSO search (2 of 2)")
        self.download.assert_not_awaited()

    async def test_real_navigation_timeout_recovers_on_the_same_page_and_matches_exact_report(self):
        attempted = []
        unblock = asyncio.Event()

        async def stall_first(route):
            attempted.append((route.request.method, route.request.url))
            if len(attempted) == 1:
                await unblock.wait()
                await route.abort()
            else:
                await self.search(route)

        await self.page.route("**/*", stall_first)
        try:
            with patch("app.receipts.SEARCH_TIMEOUT_MS", (150, 5000)):
                result = await find_matching_record(self.page, self.report, "TEST")
            self.assertEqual(result, "https://apps.aavso.org/exosite/g/18650")
            self.assertEqual(attempted[0], attempted[1])
            self.assertTrue(all(method == "GET" for method, _ in attempted))
        finally:
            unblock.set()
            await self.page.unroute_all(behavior="wait")

    async def test_rate_limit_or_explicit_backoff_stops_the_search(self):
        for status, headers in [(429, {}), (503, {"retry-after": "60"})]:
            async def unavailable(route):
                await route.fulfill(status=status, headers=headers, body="Unavailable")
            await self.page.route("**/*", unavailable)
            with patch("app.receipts.asyncio", sleep=AsyncMock()) as clock:
                with self.assertRaises(SearchUnavailable):
                    await find_matching_record(self.page, self.report, "TEST")
                clock.sleep.assert_not_awaited()
            await self.page.unroute("**/*", unavailable)
            self.download.assert_not_awaited()
