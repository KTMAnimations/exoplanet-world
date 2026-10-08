import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import async_playwright

from app.receipts import archive_matches, find_matching_record

REPORT = b'#TYPE=EXOPLANET\n#OBSCODE=TEST\n#STAR_NAME=K2-31\n#DATE_TYPE=BJD_TDB\n2459377.80506535,1.0,0.001\n'


def bundle(report, name='0018650/AAVSO_K2-31.txt'):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, report)
        archive.writestr('0018650/Dmag.txt', REPORT)
    return output.getvalue()


class ArchiveTests(unittest.TestCase):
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
        await self.context.route('**/*', self.search)
        # Browser-context API calls don't go through Playwright routes. Mock
        # only the attachment transport; the search DOM/navigation is real.
        from unittest.mock import AsyncMock, patch
        async def download(url, **kwargs):
            self.urls.append(url)
            path = urlparse(url).path
            record = path.rstrip('/').split('/')[-1]
            response = AsyncMock()
            # Exosite's displayed download links omit the trailing slash, but
            # Django redirects those URLs before serving the original ZIP.
            response.status = 200 if path.endswith('/') else 301
            response.ok = response.status == 200
            response.headers = {'content-type': 'application/zip'} if response.ok else {'location': path + '/'}
            response.body.return_value = bundle(self.records[record]) if response.ok else b''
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
        await route.fulfill(content_type='text/html', body=f'<table><tr><td>K2-31 b, TEST, 2021-06-12</td><td><a href="d/{record}">Download</a></td></tr></table>{next_link}')

    async def test_same_planet_older_report_is_skipped_and_matching_page_is_found(self):
        receipt = await find_matching_record(self.page, self.report, 'TEST')
        self.assertEqual(receipt, 'https://apps.aavso.org/exosite/g/18650')
        self.assertTrue(all('obscode=TEST' in url and 'star_name=K2-31' in url for url in self.urls if '/exosite/?' in url))
        self.assertEqual([call.args[0] for call in self.download.await_args_list], [
            'https://apps.aavso.org/exosite/d/18649/',
            'https://apps.aavso.org/exosite/d/18650/',
        ])

    async def test_no_matching_report_does_not_confirm_or_upload(self):
        self.records['18650'] = REPORT.replace(b'1.0', b'0.98')
        self.assertIsNone(await find_matching_record(self.page, self.report, 'TEST'))
        self.assertEqual(self.download.await_count, 2)

    async def test_other_observer_report_is_rejected_before_navigation(self):
        self.assertIsNone(await find_matching_record(self.page, self.report, 'OTHER'))
        self.assertEqual(self.urls, [])
