"""Verify Exosite records against the original EXOTIC report, never a row label."""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
import zlib
from pathlib import Path
from urllib.parse import urlencode, urlparse

from .automation import MAX_REPORT_BYTES, MAX_TOTAL_BYTES, goto_aavso, report_progress

SEARCH_URL = "https://apps.aavso.org/exosite/"
MAX_PAGES = 5
MAX_RECORDS = 40


def fingerprint(data: bytes) -> str:
    # Transport encoding differences only; preserve every header and measurement.
    return hashlib.sha256(data.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n")).hexdigest()


def archive_matches(data: bytes, expected: bytes) -> bool:
    if len(data) > MAX_TOTAL_BYTES:
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if len(archive.infolist()) > 100:
                return False
            for item in archive.infolist():
                name = item.filename.replace("\\", "/").rsplit("/", 1)[-1]
                if not re.match(r"(?:\d+_)?AAVSO.*\.txt$", name, re.I) or item.flag_bits & 1:
                    continue
                if item.file_size > MAX_REPORT_BYTES:
                    continue
                with archive.open(item) as source:
                    actual = source.read(MAX_REPORT_BYTES + 1)
                if len(actual) <= MAX_REPORT_BYTES and fingerprint(actual) == fingerprint(expected):
                    return True
    except (zipfile.BadZipFile, RuntimeError, OSError, ValueError, zlib.error):
        return False
    return False


async def find_matching_record(page, report: Path, observer_code: str, progress=None) -> str | None:
    expected = report.read_bytes()
    if len(expected) > MAX_REPORT_BYTES:
        return None
    text = expected.decode("utf-8-sig")
    codes = re.findall(r"^#OBSCODE\s*=\s*([^\r\n]+)", text, re.M)
    if len(codes) != 1 or codes[0].strip().upper() != observer_code.upper():
        return None
    params = dict(obscode=observer_code, in_notes="", star_name="",
                  exoplanet_name="", start_date="", end_date="", results_per_page="100", search="true")
    # AAVSO may store a different verified discovery/host alias. Search this
    # observer's records without a spelling filter; exact report bytes, not
    # names, decide whether a candidate is the submitted observation.
    url = SEARCH_URL + "?" + urlencode(params)
    visited = set()
    candidates = set()
    report_progress(progress, 92, "Checking your EXOTIC report in AAVSO search")
    # Keep this in the authenticated browser. A separate local tab cannot share
    # its challenge clearance, and a public HTTP search can return a WAF page.
    for _ in range(MAX_PAGES):
        if url in visited:
            break
        visited.add(url)
        await goto_aavso(page, url, wait_until="domcontentloaded", timeout=30_000)
        links = await page.locator('a[href]').evaluate_all("elements => elements.map(element => ({href: element.href, text: element.textContent.trim(), rel: element.rel}))")
        for link in links:
            parsed = urlparse(link["href"])
            match = re.fullmatch(r"/exosite/d/(\d+)/?", parsed.path)
            if parsed.scheme != "https" or parsed.hostname != "apps.aavso.org" or not match:
                continue
            record = match[1]
            if record in candidates:
                continue
            if len(candidates) >= MAX_RECORDS:
                return None
            candidates.add(record)
            # The search links omit '/', but Exosite redirects to this canonical
            # URL. Request it directly so redirect rejection cannot hide a ZIP.
            response = await page.context.request.get(f"https://apps.aavso.org/exosite/d/{record}/", timeout=30_000, max_redirects=0)
            try:
                if not response.ok:
                    continue
                size = response.headers.get("content-length")
                if size and (not size.isdigit() or int(size) > MAX_TOTAL_BYTES):
                    continue
                if archive_matches(await response.body(), expected):
                    return f"https://apps.aavso.org/exosite/g/{record}"
            finally:
                await response.dispose()
        next_link = next((link["href"] for link in links if link["rel"] == "next" or link["text"].lower() in {"next", "next ›", "next »", "›", "»"}), None)
        parsed = urlparse(next_link or "")
        if parsed.scheme != "https" or parsed.hostname != "apps.aavso.org" or parsed.path.rstrip("/") != "/exosite":
            break
        # Preserve the observer/target filters even if pagination links omit them.
        from urllib.parse import parse_qsl
        query = dict(parse_qsl(parsed.query))
        url = SEARCH_URL + "?" + urlencode({**query, **params})
    return None
