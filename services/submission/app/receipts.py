"""verify records against original report"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import re
import zipfile
import zlib
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urlparse

from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from .automation import MAX_REPORT_BYTES, MAX_TOTAL_BYTES, goto_aavso, report_progress, SubmissionError
from .models import SubmissionStatus
from .portal_queue import portal_idle
from .timing import stage

SEARCH_URL = "https://apps.aavso.org/exosite/"
MAX_PAGES = 5
MAX_RECORDS = 40
#deadlines only for the two gets
SEARCH_TIMEOUT_MS = (3_000, 5_000)
SEARCH_RETRY_SECONDS = 0.5
log = logging.getLogger(__name__)


class SearchUnavailable(SubmissionError):
    """aavso could not serve the search"""
    def __init__(self):
        super().__init__(SubmissionStatus.UNCERTAIN,
                         "AAVSO search is unavailable. Check the receipt again later.")


def fingerprint(data: bytes) -> str:
    #encoding differences only
    return hashlib.sha256(data.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n")).hexdigest()


def incomplete_search():
    return SubmissionError(SubmissionStatus.UNCERTAIN,
        "AAVSO's matching-report search did not finish. Check AAVSO again before trying another upload.")


def archive_matches(data: bytes, expected: bytes, *, require_readable=False) -> bool:
    def unreadable():
        if require_readable:
            raise incomplete_search()
        return False
    if len(data) > MAX_TOTAL_BYTES:
        return unreadable()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if len(archive.infolist()) > 100:
                return unreadable()
            found_report = False
            for item in archive.infolist():
                name = item.filename.replace("\\", "/").rsplit("/", 1)[-1]
                if not re.match(r"(?:\d+_)?AAVSO.*\.txt$", name, re.I):
                    continue
                found_report = True
                if item.file_size > MAX_REPORT_BYTES or item.flag_bits & 1:
                    return unreadable()
                with archive.open(item) as source:
                    actual = source.read(MAX_REPORT_BYTES + 1)
                if len(actual) <= MAX_REPORT_BYTES and fingerprint(actual) == fingerprint(expected):
                    return True
            if not found_report:
                return unreadable()
    except (zipfile.BadZipFile, RuntimeError, OSError, ValueError, zlib.error):
        return unreadable()
    return False


def search_dates(text):
    #calendar search bounds with day margin
    if "#DATE_TYPE=BJD_TDB" not in text:
        return "", ""
    try:
        times = [float(line.split(",",1)[0]) for line in text.splitlines() if line.strip() and not line.startswith("#")]
        if not times or any(not math.isfinite(value) or not 2_000_000 < value < 3_000_000 for value in times):
            return "", ""
        dates = [datetime.fromtimestamp((value-2440587.5)*86400, timezone.utc) for value in (min(times),max(times))]
        return (dates[0]-timedelta(days=1)).date().isoformat(), (dates[1]+timedelta(days=1)).date().isoformat()
    except (ValueError,OverflowError):
        return "", ""


async def downloaded_match(page, record, expected, progress):
    #gets retry upload post never does
    for attempt in range(3):
        response = None
        try:
            response = await page.context.request.get(
                f"https://apps.aavso.org/exosite/d/{record}/", timeout=30_000, max_redirects=0)
            if response.ok:
                size = response.headers.get("content-length")
                if size and (not size.isdigit() or int(size) > MAX_TOTAL_BYTES):
                    raise incomplete_search()
                return archive_matches(await response.body(), expected, require_readable=True)
            if response.status not in {408, 429} and response.status < 500:
                raise incomplete_search()
        except PlaywrightError:
            pass
        finally:
            if response is not None:
                await response.dispose()
        if attempt < 2:
            report_progress(progress, 92, "AAVSO is responding slowly; retrying the report check")
            async with portal_idle(), stage("retry_wait"):
                await asyncio.sleep(attempt + 1)
    raise incomplete_search()


async def search_page(page, url, progress):
    #incomplete search never permits upload
    for attempt, timeout in enumerate(SEARCH_TIMEOUT_MS, 1):
        try:
            response = await goto_aavso(page, url, wait_until="domcontentloaded", timeout=timeout)
            if response and response.ok:
                return
            status = response.status if response else None
            log.warning("AAVSO report search answered %s (try %d)", status, attempt)
            if response and status not in {408, 429} and status < 500:
                raise incomplete_search()
            #no quick retry when backing off
            if response and (status == 429 or response.headers.get("retry-after")):
                raise SearchUnavailable()
        except PlaywrightError as exc:
            log.warning("AAVSO report search did not load (try %d): %s", attempt, type(exc).__name__)
            if isinstance(exc, PlaywrightTimeout):
                #cancel timed out get locally
                try:
                    await page.goto("about:blank", wait_until="commit", timeout=500)
                except PlaywrightError as reset_error:
                    raise SearchUnavailable() from reset_error
        if attempt < len(SEARCH_TIMEOUT_MS):
            report_progress(progress, 92, f"Retrying AAVSO search ({attempt + 1} of {len(SEARCH_TIMEOUT_MS)})")
            async with portal_idle(), stage("retry_wait"):
                await asyncio.sleep(SEARCH_RETRY_SECONDS)
    raise SearchUnavailable()


async def find_matching_record(page, report: Path, observer_code: str, progress=None,
                               checked: set[str] | None = None) -> str | None:
    expected = report.read_bytes()
    if len(expected) > MAX_REPORT_BYTES:
        return None
    text = expected.decode("utf-8-sig")
    codes = re.findall(r"^\s*#OBSCODE\s*=\s*([^\r\n]+)", text, re.M)
    if len(codes) != 1 or codes[0].strip().upper() != observer_code.upper():
        return None
    start, end = search_dates(text)
    params = dict(obscode=observer_code, in_notes="", star_name="",
                  exoplanet_name="", start_date=start, end_date=end, results_per_page="100", search="true")
    #search observer records without spelling filter
    url = SEARCH_URL + "?" + urlencode(params)
    visited = set()
    candidates = set()
    complete = False
    #keep search in authenticated browser
    for page_number in range(1, MAX_PAGES + 1):
        report_progress(progress, 92, f"Searching AAVSO records · page {page_number}, {len(candidates)} reports checked")
        if url in visited:
            raise incomplete_search()
        visited.add(url)
        await search_page(page, url, progress)
        #read one snapshot of the page
        listing = await page.evaluate(r"""() => {
          const observer = document.querySelector('input[name="obscode"]');
          if (!observer || !document.querySelector('input[name="start_date"]')) return null;
          const text = document.body.innerText;
          const position = text.match(/\bpage\s+(\d{1,4})\s+of\s+(\d{1,4})\b/i);
          return {
            observer: observer.value.trim(),
            empty: /No results were found/i.test(text),
            position: position && [Number(position[1]), Number(position[2])],
            links: [...document.querySelectorAll('a[href]')].map(a => ({href: a.href, text: a.textContent.trim(), rel: a.rel})),
          };
        }""")
        if not listing or (listing["observer"] and listing["observer"].upper() != observer_code.upper()):
            raise SearchUnavailable()
        links = listing["links"]
        position = listing["position"]
        if position and (position[0] != page_number or position[1] < page_number):
            raise incomplete_search()
        page_records = []
        overflow = False
        for link in links:
            parsed = urlparse(link["href"])
            match = re.fullmatch(r"/exosite/d/(\d+)/?", parsed.path)
            if parsed.scheme != "https" or parsed.hostname != "apps.aavso.org" or not match:
                continue
            record = match[1]
            if record in candidates or record in page_records:
                continue
            if len(candidates) + len(page_records) >= MAX_RECORDS:
                overflow = True
                break
            page_records.append(record)
        if not page_records and not overflow:
            if page_number != 1 or not listing["empty"] or not listing["observer"]:
                raise incomplete_search()
        #search new records first
        if checked:
            page_records.sort(key=checked.__contains__)
        for record in page_records:
            candidates.add(record)
            #request canonical url directly
            report_progress(progress, 92, f"Checking AAVSO report {record} against your EXOTIC report")
            if await downloaded_match(page, record, expected, progress):
                return f"https://apps.aavso.org/exosite/g/{record}"
            if checked is not None:
                checked.add(record)
        if overflow:
            raise incomplete_search()
        if position:
            if page_number == position[1]:
                complete = True
                break
            url = SEARCH_URL + "?" + urlencode({**params, "page": page_number + 1})
            continue
        next_link = next((link["href"] for link in links if link["rel"] == "next" or link["text"].lower() in {"next", "next ›", "next »", "›", "»"}), None)
        parsed = urlparse(next_link or "")
        if parsed.scheme != "https" or parsed.hostname != "apps.aavso.org" or parsed.path.rstrip("/") != "/exosite":
            complete = next_link is None
            break
        #keep observer and target filters
        from urllib.parse import parse_qsl
        query = dict(parse_qsl(parsed.query))
        url = SEARCH_URL + "?" + urlencode({**query, **params})
    if not complete:
        raise incomplete_search()
    return None
