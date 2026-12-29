"""Bounded public MAST Roman requests. Never expose temporary object-store URLs."""

from __future__ import annotations

import datetime as dt
import email.utils
import json
import time
from typing import TypeVar
from collections.abc import Callable
from urllib.parse import urlsplit

import requests

API = "https://mast.stsci.edu/search/roman_wfi/api/v0.1"
_MAX_JSON = 8 * 1024**2
_TIMEOUT = (15, 105)
_T = TypeVar("_T")
Cancel = Callable[[], None] | None
Progress = Callable[[str], None] | None


class ArchiveError(RuntimeError):
    """An archive operation failed or returned inconsistent evidence."""


class RevisionChanged(ArchiveError):
    """The advertised public product changed or disappeared. Repeat discovery."""


class Retryable(ArchiveError):
    def __init__(self, message: str, retry_after: str | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def session() -> requests.Session:
    client = requests.Session()
    # This API is public. Never forward a user's .netrc credentials.
    client.trust_env = False
    client.headers.update(
        {"User-Agent": "ExoplanetWorld-Roman/1.0", "Accept-Encoding": "identity"}
    )
    return client


def _pause(seconds: float, cancel: Cancel) -> None:
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        if cancel:
            cancel()
        time.sleep(min(0.25, left))


def _delay(value: str | None, attempt: int) -> float:
    seconds = 2**attempt
    if value:
        try:
            delay = int(value)
        except ValueError:
            try:
                when = email.utils.parsedate_to_datetime(value)
                delay = (when - dt.datetime.now(dt.UTC)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                return seconds
        if delay > 60:
            raise ArchiveError("MAST requested a longer wait. Retry the job later.")
        seconds = max(seconds, delay)
    return seconds


def retry(
    task: Callable[[], _T], *, cancel: Cancel, progress: Progress, attempts: int = 4
) -> _T:
    if type(attempts) is not int or not 1 <= attempts <= 4:
        raise ValueError("Choose one to four transfer attempts.")
    for attempt in range(attempts):
        if cancel:
            cancel()
        try:
            return task()
        except (requests.RequestException, Retryable) as exc:
            # requests exceptions may contain a private, signed S3 query string.
            message = str(exc) if isinstance(exc, Retryable) else type(exc).__name__
            after = exc.retry_after if isinstance(exc, Retryable) else None
        if attempt + 1 == attempts:
            count = "one attempt" if attempts == 1 else f"{attempts} attempts"
            raise ArchiveError(f"MAST request failed after {count} ({message}).")
        seconds = _delay(after, attempt)
        if progress:
            progress(f"MAST retry in {seconds:g} s ({message}).")
        _pause(seconds, cancel)
    raise AssertionError("Unreachable")


def _check(response: requests.Response, accepted: tuple[int, ...]) -> None:
    status = response.status_code
    if status in (408, 425, 429, 500, 502, 503, 504):
        raise Retryable(f"HTTP {status}", response.headers.get("Retry-After"))
    if status not in accepted:
        raise ArchiveError(f"MAST returned HTTP {status}.")


def query(
    client: requests.Session,
    endpoint: str,
    payload: dict,
    *,
    cancel: Cancel,
    progress: Progress,
) -> dict:
    if endpoint not in ("search", "post_list_products"):
        raise ValueError("Unknown Roman MAST endpoint.")

    def attempt() -> dict:
        with client.post(
            f"{API}/{endpoint}",
            json=payload,
            timeout=_TIMEOUT,
            stream=True,
            allow_redirects=False,
        ) as response:
            _check(response, (200,))
            raw = bytearray()
            for chunk in response.iter_content(128 * 1024):
                if cancel:
                    cancel()
                if len(raw) + len(chunk) > _MAX_JSON:
                    raise ArchiveError(f"MAST {endpoint} exceeded the response limit.")
                raw.extend(chunk)
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            raise Retryable(f"Invalid JSON from MAST {endpoint}") from None
        if not isinstance(data, dict) or data.get("messages") or data.get("error"):
            raise ArchiveError(f"MAST {endpoint} returned errors or warnings.")
        return data

    return retry(attempt, cancel=cancel, progress=progress)


def _allowed_location(url: str, object_path: str) -> bool:
    try:
        parts = urlsplit(url)
        return (
            parts.scheme == "https"
            and parts.netloc
            in (
                "stpubdata.s3.us-east-1.amazonaws.com:443",
                "stpubdata.s3.us-east-1.amazonaws.com",
                "stpubdata.s3.amazonaws.com:443",
                "stpubdata.s3.amazonaws.com",
            )
            and parts.path == object_path
            and not parts.fragment
        )
    except ValueError:
        return False


def open_product(
    client: requests.Session,
    filename: str,
    object_path: str,
    headers: dict[str, str],
) -> requests.Response:
    """Caller closes the response. Only MAST can redirect to the exact public key."""
    response = client.get(
        f"{API}/retrieve_product",
        params={"product_name": filename},
        headers=headers,
        timeout=_TIMEOUT,
        stream=True,
        allow_redirects=False,
    )
    if response.status_code in (301, 302, 303, 307, 308):
        with response:
            url = response.headers.get("Location", "")
            if not _allowed_location(url, object_path):
                raise ArchiveError("Unrecognized Roman public product redirect.")
        response = client.get(
            url, headers=headers, timeout=_TIMEOUT, stream=True, allow_redirects=False
        )
    try:
        if response.status_code in (404, 410):
            raise RevisionChanged(
                f"MAST product {filename} is no longer available (HTTP {response.status_code})."
            )
        _check(response, (200, 206, 304, 416))
    except ArchiveError:
        response.close()
        raise
    return response
