"""public banzai sequences from lco archive"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
from threading import Event, Lock
import time
from urllib.parse import urlparse
import shutil

from astropy.io import fits
import requests

from .executions import check_cancelled
from .catalog_targets import planet_host, provider_target_aliases
from .lco_credentials import headers as archive_headers, page_size as archive_page_size

API = "https://archive-api.lco.global/frames/"
SOURCE = "https://archive.lco.global/"
MANIFEST = "lco-source.json"
MAX_PIXELS = 4096 * 4096
MAX_FILE = 256 * 1024**2
PROBE_BYTES = 32 * 1024
LISTING_TTL = 300
PAGE_SIZE = 100
MAX_PAGES = 10
MAX_SEQUENCE_PAGES = 100
IMPORT_LOCK = Lock()
#check space during other downloads
PROBE_LOCK = Lock()


def query(target: str, start: str = "", end: str = "", request_id: str = "", *,
          camera: str = "", filter: str = "", site: str = "", telescope_id: str = "", page: str = "", grouping: str = "") -> dict:
    target = re.sub(r"\s+", " ", target.strip())
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+'()\-]{2,79}", target):
        raise ValueError("Enter a planet or host star, for example HAT-P-32.")
    #strip planet suffix from archive search
    target = planet_host(target) or re.sub(r"(?<=\d)[b-z]$", "", target)
    for value in (start, end):
        if value and (not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) or date.fromisoformat(value).isoformat() != value or not 2000 <= date.fromisoformat(value).year <= 2100):
            raise ValueError("Choose valid search dates.")
    if start and end and start > end:
        raise ValueError("The end date must be on or after the start date.")
    if not isinstance(request_id, str) or request_id and not re.fullmatch(r"[1-9][0-9]{0,14}", request_id):
        raise ValueError("Choose a valid LCO observing request.")
    if grouping not in {"", "night"}:
        raise ValueError("Choose a valid observing-dataset grouping.")
    scope = {"camera": camera, "filter": filter, "site": site, "telescope_id": telescope_id}
    if any(not isinstance(value, str) or value and not re.fullmatch(r"[A-Za-z0-9_+.*-]{1,40}" if key == "filter" else r"[A-Za-z0-9_+.-]{1,40}", value) for key, value in scope.items()):
        raise ValueError("Choose a valid LCO instrument and filter.")
    if not isinstance(page, str) or page and not re.fullmatch(r"0|[1-9][0-9]{0,2}", page):
        raise ValueError("Choose a valid archive page.")
    return {"target": target, "start": start, "end": end, **({"request_id": request_id} if request_id else {}),
            **{key: value for key, value in scope.items() if value}, **({"page": page} if page else {}), **({"grouping": grouping} if grouping else {})}


def target_key(value: str) -> str:
    from .catalog_targets import planet_catalog_key, planet_host
    return planet_catalog_key(planet_host(value) or re.sub(r"(?:\s+[b-z]|(?<=\d)[b-z])$", "", value.strip()))


def stamp(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)


def read_response(response, limit: int, cancelled: Event | None = None, *, deadline: float | None = None) -> bytes:
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("LCO did not return a complete file. Retry later.")
    if int(response.headers.get("Content-Length", 0)) > limit:
        raise ValueError("This LCO file exceeds the import size limit.")
    chunks, total = [], 0
    for chunk in response.iter_content(1024 * 1024):
        check_cancelled(cancelled)
        if deadline is not None and time.monotonic() > deadline:
            raise requests.Timeout("LCO image download exceeded its time limit.")
        total += len(chunk)
        if total > limit:
            raise ValueError("This LCO response exceeds the import size limit.")
        chunks.append(chunk)
    return b"".join(chunks)


def api_json(path: str = "", params: dict | None = None, cancelled: Event | None = None, *,
             timeout=(5, 15), attempts: int = 2, session=None):
    #only follow server built paths
    headers = archive_headers()
    for attempt in range(attempts):
        check_cancelled(cancelled)
        try:
            if session is not None:
                #reuse connection but clear cookies
                session.cookies.clear()
            with (session or requests).get(API + path, params=params, headers=headers, timeout=timeout, stream=True, allow_redirects=False) as response:
                if headers and response.status_code in {401, 403}:
                    raise ValueError("LCO rejected the configured archive API token. Check its value and account access.")
                data = read_response(response, 8 * 1024**2, cancelled)
            return json.loads(data)
        except (requests.RequestException, json.JSONDecodeError) as exc:
            if attempt == attempts - 1:
                raise ValueError("LCO’s archive is temporarily unavailable. Try again later.") from exc


@contextmanager
def api_connection(api=None):
    """one connection pool per lookup"""
    if api is not None:
        yield api
        return
    with requests.Session() as session:
        def request(**kwargs):
            return api_json(**kwargs, session=session)
        yield request


def frame_record(raw: dict, search: dict) -> dict | None:
    try:
        observed = stamp(raw["observation_date"])
        public = stamp(raw["public_date"])
        filename = raw["filename"]
        exposure = float(raw["exposure_time"])
        if (type(raw["id"]) is not int or raw["id"] <= 0 or raw["reduction_level"] != 91
                or raw["configuration_type"] != "EXPOSE" or public > datetime.now(timezone.utc)
                or target_key(raw["target_name"]) != target_key(search["target"])
                or not re.fullmatch(r"[a-z0-9]+-[a-z0-9]+-\d{8}-\d+-e91\.fits\.fz", filename, re.I)
                or not math.isfinite(exposure) or exposure <= 0):
            return None
        night = date.fromisoformat(raw["observation_day"]).isoformat()
        if search["start"] and night < search["start"] or search["end"] and night > search["end"]:
            return None
        if search.get("request_id") and str(raw.get("request_id")) != search["request_id"]:
            return None
        site, telescope, camera, filter_name = (str(raw[key]).strip() for key in ("site_id", "telescope_id", "instrument_id", "primary_optical_element"))
        if not all(re.fullmatch(r"[A-Za-z0-9_+.-]{1,40}", value) for value in (site, telescope, camera)) or not re.fullmatch(r"[A-Za-z0-9_+.*-]{1,40}", filter_name):
            return None
        scope = {"site": site, "telescope_id": telescope, "camera": camera, "filter": filter_name}
        if any(search.get(key) and search[key] != value for key, value in scope.items()):
            return None
        return {"id": raw["id"], "filename": filename, "target": raw["target_name"], "observed_at": observed.isoformat(),
                "night": night, "site": site, "telescope_id": telescope, "telescope": f"LCO {site.upper()} {telescope}",
                "camera": camera, "filter": filter_name, "exposure": exposure, "request": raw.get("request_id"),
                "proposal": str(raw.get("proposal_id", ""))[:100]}
    except (ValueError, TypeError, KeyError):
        return None


def group_runs(frames: list[dict], incomplete_night: str | None = None, leading_night: str | None = None, *, combine_requests=False) -> list[dict]:
    groups = {}
    for frame in frames:
        #group frames by requested cadence
        exposure = round(frame["exposure"]) if frame["exposure"] >= 1 else round(frame["exposure"], 2)
        fields = ("night", "target", "site", "telescope", "camera", "filter")
        key = (*tuple(frame[field] for field in fields), *(() if combine_requests else (frame["request"],)), exposure)
        groups.setdefault(key, []).append(frame)
    runs = []
    for files in groups.values():
        files.sort(key=lambda frame: (frame["observed_at"], frame["id"]))
        first = files[0]
        incomplete = first["night"] in {incomplete_night, leading_night}
        reason = "Full sequence not loaded." if incomplete else None
        if len(files) < 5 and not incomplete:
            reason = "At least five frames are needed for a reduction."
        runs.append({**{field: first[field] for field in ("target", "night", "site", "telescope", "camera", "exposure", "filter")},
                     "id": hashlib.sha256(json.dumps([frame["id"] for frame in files]).encode()).hexdigest(),
                     "provider": "lco", "exposure": round(first["exposure"]) if first["exposure"] >= 1 else round(first["exposure"], 2),
                     "dataset_scope": "night" if combine_requests else str(first["request"] or ""),
                     "request_ids": sorted({str(frame["request"]) for frame in files if re.fullmatch(r"[1-9][0-9]{0,14}", str(frame.get("request")))}),
                     "start": first["observed_at"],
                     "end": files[-1]["observed_at"], "frames": len(files), "darks": 0, "calibrated": True,
                     "import_error": reason, "incomplete": incomplete, "files": files})
    return sorted(runs, key=lambda run: run["start"], reverse=True)


@dataclass
class _Batch:
    started: float
    links: dict
    estimates: dict[str, tuple[int, int, int]] = field(default_factory=dict)

    def fresh_links(self):
        return self.links if time.monotonic() - self.started < 20 else None


class Archive:
    def __init__(self, *, api=None, remember=True, page_size=None):
        self.api = api
        self.remember = remember
        self.page_size = page_size
        self.lock = Lock()
        self.cache = OrderedDict()
        #signed links stay out of listings
        self._links = {}

    def cached_listing(self, **search):
        """read last search without refreshing"""
        key = json.dumps(query(**search), sort_keys=True)
        with self.lock:
            cached = self.cache.get(key)
            if cached:
                self.cache.move_to_end(key)
                return self.visible(cached[1])
        return None

    def listing(self, target: str, start: str = "", end: str = "", request_id: str = "", *, camera: str = "",
                filter: str = "", site: str = "", telescope_id: str = "", page: str = "", grouping: str = "", resolve_aliases: bool = True, refresh: bool = False) -> dict:
        scope = {"camera": camera, "filter": filter, "site": site, "telescope_id": telescope_id}
        search = query(target, start, end, request_id, **scope, page=page, grouping=grouping)
        key = json.dumps(search, sort_keys=True)
        with self.lock:
            cached = self.cache.get(key)
            if not refresh and cached and time.monotonic() - cached[0] < LISTING_TTL:
                self.cache.move_to_end(key)
                return self.visible(cached[1])
        #browser pages fixed while checks use more
        size = self.page_size() if callable(self.page_size) else self.page_size or PAGE_SIZE
        if page:
            size = PAGE_SIZE
        params = {"OBJECT": search["target"], "RLEVEL": 91, "OBSTYPE": "EXPOSE", "limit": size,
                  "ordering": "-observation_date"}
        if request_id:
            params["REQNUM"] = request_id
        for field, parameter in (("camera", "INSTRUME"), ("filter", "FILTER"), ("site", "SITEID"), ("telescope_id", "TELID")):
            if search.get(field):
                params[parameter] = search[field]
        if start:
            params["start"] = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
        if end:
            params["end"] = (date.fromisoformat(end) + timedelta(days=2)).isoformat()
        #only exact live search replaces first scan
        exact = (not page and start and start == end and all(scope.values())
                 and (grouping == "night" or request_id))
        links = {}
        frames, seen, has_more, boundary, leading = [], set(), False, None, None
        started = time.monotonic()
        page_limit = 1 if page else MAX_SEQUENCE_PAGES if all(scope.values()) else MAX_PAGES
        with api_connection(self.api) as api:
            for scan_page in range(page_limit):
                if scan_page and time.monotonic() - started > 30:
                    break
                payload = api(params={**params, "offset": (int(page or 0) + scan_page) * size})
                if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                    raise ValueError("LCO returned an unreadable archive listing. Try again later.")
                for raw in payload["results"]:
                    if not isinstance(raw, dict):
                        continue
                    if leading is None and page and int(page) > 0:
                        leading = raw.get("observation_day")
                    frame = frame_record(raw, search)
                    if frame and frame["id"] not in seen:
                        seen.add(frame["id"])
                        frames.append(frame)
                        if exact and len(links) < 2000:
                            url = raw.get("url")
                            if isinstance(url, str) and len(url) < 4096 and safe_download(url, frame["filename"]):
                                links[frame["id"]] = {"url": url}
                    elif frame:
                        #repeated ids mean moving page boundaries
                        exact = False
                    boundary = raw.get("observation_day")
                #keep paging until a short page
                has_more = bool(payload.get("next")) or len(payload["results"]) >= size
                if not has_more:
                    break
        runs = group_runs(frames, boundary if has_more else None, leading, combine_requests=grouping == "night")
        if frames and self.remember and os.environ.get("EXOPLANET_WORLD_WORK_ROOT"):
            #browsing also expands shared host chooser
            from .lco_recent import recent_targets
            try:
                recent_targets.observe(frames)
            except (OSError, ValueError):
                pass
        if not runs and resolve_aliases:
            try:
                alternatives = provider_target_aliases(search["target"])
            except (OSError, ValueError, TypeError):
                alternatives = []
            for alternative in alternatives:
                if alternative == search["target"]:
                    continue
                if time.monotonic() - started > 30:
                    has_more = True
                    break
                try:
                    alternate = query(alternative, start, end, request_id, **scope, page=page, grouping=grouping)
                except ValueError:
                    continue
                self.listing(**alternate, resolve_aliases=False, refresh=refresh)
                with self.lock:
                    cached = self.cache.get(json.dumps(alternate, sort_keys=True))
                    raw_runs = cached[1]["runs"] if cached else []
                    runs.extend({**run, "_query": alternate} for run in raw_runs if run["id"] not in {existing["id"] for existing in runs})
                    has_more = has_more or bool(cached and cached[1].get("truncated"))

        result = {"runs": runs, "query": search, "source_url": SOURCE, "truncated": has_more,
                  "fetched_at": datetime.now(timezone.utc).isoformat()}
        if page:
            current = int(page)
            if has_more and current < 999:
                result["next_query"] = {**search, "page": str(current + 1)}
            if current:
                result["previous_query"] = {**search, "page": str(current - 1)}
        with self.lock:
            self._links.pop(key, None)
            if exact and frames and not has_more and len(links) == len(frames):
                self._links[key] = _Batch(started, links)
            self.cache[key] = (time.monotonic(), result)
            self.cache.move_to_end(key)
            while len(self.cache) > 12:
                old_key, _ = self.cache.popitem(last=False)
                self._links.pop(old_key, None)
        return self.visible(result)

    @staticmethod
    def visible(listing):
        from .lco_host_catalog import archive_target

        runs = []
        for run in listing["runs"]:
            visible = {key: value for key, value in run.items() if key not in {"files", "_query"}}
            visible.update(archive_target(run["target"]))
            visible["science_files"] = [frame["filename"] for frame in run["files"]]
            if run["incomplete"] and run["import_error"] == "Full sequence not loaded.":
                scope = run["dataset_scope"]
                first = run["files"][0]
                refined = {**{key: value for key, value in run.get("_query", listing["query"]).items() if key != "page"}, "start": run["night"], "end": run["night"],
                           **{field: first[field] for field in ("camera", "filter", "site", "telescope_id")}}
                if re.fullmatch(r"[1-9][0-9]{0,14}", scope) and listing["query"].get("grouping") != "night":
                    refined["request_id"] = scope
                if refined != listing["query"]:
                    visible["refine_query"] = refined
                else:
                    visible["import_error"] = "Still incomplete. Try again later or open the source directory."
            runs.append(visible)
        return {**listing, "runs": runs}

    def take_verified_links(self, manifest):
        """one handoff per identical complete sequence"""
        with self.lock:
            batch = self._verified_batch_locked(manifest)
            if not batch:
                return None
            links = batch.fresh_links()
            #consume links without losing measurements
            batch.links = {}
            return links or None

    def _verified_batch_locked(self, manifest):
        key = json.dumps(manifest["query"], sort_keys=True)
        batch = self._links.get(key)
        cached = self.cache.get(key)
        if not batch or not cached or time.monotonic() - cached[0] >= LISTING_TTL:
            return None
        for run in cached[1]["runs"]:
            if (run["id"] == manifest["id"] and not run["import_error"]
                    and run["files"] == manifest["files"] and run["night"] == manifest["query"]["start"]):
                return batch
        return None

    def first_image(self, manifest, root, pending):
        """Estimate first-frame storage without consuming the verified links."""
        from .lco_resources import initial_import_bytes
        from .storage import StorageFullError, require_space
        if not manifest.get("files") or not manifest.get("query"):
            return None
        with self.lock:
            batch = self._verified_batch_locked(manifest)
            if not batch:
                return None
            #retry estimates outlive signed link handoff
            if manifest["id"] in batch.estimates:
                return batch.estimates[manifest["id"]]
            links = batch.fresh_links()
        #only probe under disk pressure
        try:
            require_space(root, pending + initial_import_bytes(manifest, (4 * MAX_PIXELS, 4096, 4096)))
            return None
        except StorageFullError:
            require_space(root, pending + initial_import_bytes(manifest))
        if not links:
            #refresh only previously verified exact listings
            try:
                self.listing(**manifest["query"], refresh=True, resolve_aliases=False)
            except (requests.RequestException, OSError, ValueError):
                return None
            with self.lock:
                batch = self._verified_batch_locked(manifest)
                if not batch:
                    return None
                links = batch.fresh_links()
                if not links:
                    return None
        if not PROBE_LOCK.acquire(blocking=False):
            #defer instead of assuming zero bytes
            raise StorageFullError("Storage is low. Try again when space is available.")
        try:
            first = manifest["files"][0]
            url = links[first["id"]]["url"]
            if safe_download(url, first["filename"]):
                size = _measure_first_image(url, first)
                with self.lock:
                    current = self._verified_batch_locked(manifest)
                    if size and current:
                        current.estimates[manifest["id"]] = size
                        return size
        except (requests.RequestException, OSError, ValueError, KeyError, TypeError, OverflowError,
                EOFError, IndexError, AttributeError, fits.verify.VerifyError):
            #fall back without logging signed links
            return None
        finally:
            PROBE_LOCK.release()

    def select(self, run_id: str, search: dict):
        clean = query(**search)
        key = json.dumps(clean, sort_keys=True)
        with self.lock:
            cached = self.cache.get(key)
        if not cached or time.monotonic() - cached[0] >= LISTING_TTL:
            self.listing(**clean)
        with self.lock:
            cached = self.cache.get(key)
            for run in cached[1]["runs"] if cached else []:
                if run["id"] == run_id:
                    if run["import_error"]:
                        raise ValueError(run["import_error"])
                    return {**run, "query": run.get("_query", clean), "source_url": SOURCE}
            if cached and cached[1].get("truncated"):
                raise ValueError("LCO could not load the complete sequence. Retry the import.")
        raise ValueError("This LCO sequence changed. Search again before importing it.")


archive = Archive(page_size=archive_page_size)


def safe_download(url: str, filename: str) -> bool:
    parsed = urlparse(url)
    return (parsed.scheme == "https" and parsed.netloc in {"archive-lco-global.s3.us-west-2.amazonaws.com", "archive-lco-global.s3.amazonaws.com"}
            and parsed.path.endswith("/" + filename) and not parsed.fragment
            and re.fullmatch(r"/[A-Za-z0-9_./-]+", parsed.path) is not None and "/../" not in parsed.path)


def _measure_first_image(url, expected):
    span = f"0-{PROBE_BYTES - 1}"
    headers = {"Range": "bytes=" + span, "Accept-Encoding": "identity"}
    with requests.Session() as session:
        session.trust_env = False
        deadline = time.monotonic() + 3
        with session.get(url, headers=headers, stream=True, timeout=(2, 2), allow_redirects=False) as response:
            match = re.fullmatch(rf"bytes {span}/([1-9][0-9]{{4,8}})", response.headers.get("Content-Range", ""))
            if (response.status_code != 206 or response.history or not match
                    or response.headers.get("Content-Length") != str(PROBE_BYTES)
                    or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                    or "Transfer-Encoding" in response.headers):
                return None
            total = int(match[1])
            if not PROBE_BYTES < total <= MAX_FILE or total % 2880:
                return None
            raw = bytearray()
            for chunk in response.iter_content(8192):
                if time.monotonic() > deadline or len(raw) + len(chunk) > PROBE_BYTES:
                    return None
                raw.extend(chunk)
            if len(raw) != PROBE_BYTES:
                return None
    #only trust complete unambiguous science headers
    if not raw.startswith(b"SIMPLE  ="):
        return None
    stream = io.BytesIO(raw)
    primary = fits.Header.fromfile(stream)
    if not raw.startswith(b"XTENSION=", stream.tell()):
        return None
    image = fits.Header.fromfile(stream)
    for header in (primary, image):
        keys = [key for key in header if key not in ("", "COMMENT", "HISTORY")]
        if len(keys) != len(set(keys)):
            return None
    width, height = image.get("ZNAXIS1"), image.get("ZNAXIS2")
    if (primary.get("SIMPLE") is not True or primary.get("NAXIS") != 0 or primary.get("EXTEND") is not True
            or image.get("XTENSION") != "BINTABLE" or image.get("EXTNAME") != "SCI" or image.get("BITPIX") != 8
            or image.get("ZIMAGE") is not True or image.get("ZNAXIS") != 2 or image.get("NAXIS") != 2
            or image.get("ZCMPTYPE") != "RICE_1" or image.get("ZBITPIX") != -32
            or type(width) is not int or type(height) is not int or min(width, height) <= 0
            or width * height > MAX_PIXELS or image.get("ZTILE1") != width or image.get("ZTILE2") != 1
            or image.get("NAXIS2") != height or image.get("GCOUNT") != 1
            or any(type(image.get(key)) is not int or image[key] <= 0 for key in ("NAXIS1", "PCOUNT"))
            or stream.tell() + image["NAXIS1"] * height + image["PCOUNT"] >= total):
        return None
    _check_selection(image, expected)
    return total, width, height


def validate_image(data: bytes, expected: dict) -> tuple[int, int]:
    header = validated_header(data, expected)
    return header["NAXIS1"], header["NAXIS2"]


def validated_header(data: bytes, expected: dict) -> fits.Header:
    with fits.open(io.BytesIO(data), memmap=False) as hdus:
        hdus.verify("exception")
        from .lco_pixels import banzai_structure
        _, header, _, _ = banzai_structure(hdus)
        width, height = header.get("NAXIS1", 0), header.get("NAXIS2", 0)
        if header.get("NAXIS") != 2 or width <= 0 or height <= 0 or width * height > MAX_PIXELS:
            raise ValueError("This LCO camera exceeds the supported image size (16.8 million pixels).")
        _check_selection(header, expected)
        return header


def _check_selection(header, expected):
    if (str(header.get("ORIGIN", "")).upper() != "LCOGT" or header.get("RLEVEL") != 91
            or target_key(str(header.get("OBJECT", ""))) != target_key(expected["target"])
            or str(header.get("SITEID", "")).lower() != expected["site"].lower()
            or str(header.get("TELID", "")) != expected["telescope_id"]
            or str(header.get("INSTRUME", "")) != expected["camera"]
            or str(header.get("FILTER", "")) != expected["filter"]
            or not math.isclose(float(header.get("EXPTIME", -1)), expected["exposure"], abs_tol=.01)
            or abs((stamp(str(header.get("DATE-OBS", ""))) - stamp(expected["observed_at"])).total_seconds()) > 1):
        raise ValueError("A downloaded LCO image does not match the selected sequence.")
    if not all(str(header.get(key, "")).strip() not in {"", "UNKNOWN", "N/A", "None"} for key in ("L1IDBIAS", "L1IDFLAT")):
        raise ValueError("LCO’s bias/flat calibration provenance is missing. Choose another sequence.")
    from .lco_filters import is_qhy_camera
    if (is_qhy_camera(header)
            and stamp(str(header["DATE-OBS"])).date() < date(2024, 7, 19)
            and header.get("REQTIME") is not None and float(header["REQTIME"]) < .099):
        raise ValueError("QHY600 exposures below 0.1 s have known timing/exposure metadata errors. Choose another sequence.")


def download_image(session, url, root, cancelled, progress, index, total):
    """retry transient failures to save nights"""
    from .lco_resources import download_limit
    from .storage import require_space
    for attempt in range(3):
        check_cancelled(cancelled)
        require_space(root)
        try:
            deadline = time.monotonic() + 120
            with session.get(url, stream=True, timeout=(5, 30), allow_redirects=False) as response:
                return read_response(response, min(MAX_FILE, download_limit()), cancelled, deadline=deadline)
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else None
            transient = status is None or status in {408, 429} or status >= 500
            if attempt == 2 or not transient:
                raise ValueError("Could not download an LCO image. Retry the import; no frames were skipped.") from exc
            progress(3 + int(12 * index / total), f"Retrying LCO FITS {index+1} of {total} ({attempt+2}/3)")
            if cancelled.wait(attempt + 1):
                check_cancelled(cancelled)


def _needs_import(root: Path) -> bool:
    return (root / MANIFEST).is_file() and not (root / "lco.zip").is_file() and not (root / "dataset/lco-provenance.json").is_file()


def import_archive(root: Path, progress, cancelled: Event) -> dict[str, fits.Header] | None:
    check_cancelled(cancelled)
    #unrelated observations do not need this lock
    if not _needs_import(root):
        return
    #block overlapping big downloads on same space
    waiting = False
    while not IMPORT_LOCK.acquire(timeout=.25):
        check_cancelled(cancelled)
        if not waiting:
            progress(3, "Waiting for another LCO import to finish")
            waiting = True
    try:
        check_cancelled(cancelled)
        return _import_archive(root, progress, cancelled)
    finally:
        IMPORT_LOCK.release()


def _refresh_sequence(manifest, started, cancelled):
    #refresh request in pages to save quota
    files = manifest["files"]
    first = files[0]
    combine_requests = manifest["query"].get("grouping") == "night"
    size = archive_page_size()
    current_frames, raw_by_id = [], {}
    complete = False
    with api_connection() as api:
        for page in range(MAX_SEQUENCE_PAGES):
            if time.monotonic() - started > 90:
                break
            payload = api(params={"OBJECT": manifest["query"]["target"], "RLEVEL": 91, "OBSTYPE": "EXPOSE",
                              **({"REQNUM": manifest["query"].get("request_id") or first["request"]}
                                 if not combine_requests or manifest["query"].get("request_id") else {}),
                              "INSTRUME": first["camera"], "FILTER": first["filter"],
                              "SITEID": first["site"], "TELID": first["telescope_id"], "limit": size, "offset": page * size,
                              "start": (date.fromisoformat(first["night"]) - timedelta(days=1)).isoformat(),
                              "end": (date.fromisoformat(first["night"]) + timedelta(days=2)).isoformat()}, cancelled=cancelled)
            rows = payload.get("results")
            if not isinstance(rows, list):
                raise ValueError("LCO returned an unreadable frame list.")
            for raw in rows:
                record = frame_record(raw, manifest["query"])
                if record:
                    raw_by_id[record["id"]] = raw
                    current_frames.append(record)
            if len(rows) < size and not payload.get("next"):
                complete = True
                break
    if not complete:
        raise ValueError("Could not verify the complete LCO sequence. Retry the lookup; no frames were imported.")
    fresh = next((run for run in group_runs(current_frames, combine_requests=combine_requests)
                  if run["id"] == manifest["id"]), None)
    if not fresh or fresh["files"] != files:
        raise ValueError("This LCO sequence changed or is no longer public. Search again; no frames were skipped.")
    return raw_by_id


def _import_archive(root: Path, progress, cancelled: Event) -> dict[str, fits.Header] | None:
    source, destination = root / MANIFEST, root / "dataset"
    #recheck after waiting for another download
    if not _needs_import(root):
        return
    manifest = json.loads(source.read_text())
    files = manifest["files"]
    if destination.exists():
        raise ValueError("This import already has a dataset. Start a new import to preserve it.")
    #clear scratch folders from killed downloads
    for previous in root.glob(".lco-downloading-*"):
        if re.fullmatch(r"\.lco-downloading-[a-z0-9_]{8}", previous.name) and previous.is_dir() and not previous.is_symlink():
            shutil.rmtree(previous)
    from .lco_downloads import DownloadCache
    #keep finished originals across restarts
    cache = DownloadCache(root, manifest)
    total, provenance, shape = 0, {}, None
    headers = {}
    remaining_cards = 100_000
    from .lco_resources import check_import_space, memory_required
    from .lco_prefetch import prefetch_images
    resources = {}
    started = time.monotonic()
    progress(3, "Checking the complete LCO sequence")
    check_cancelled(cancelled)
    raw_by_id = archive.take_verified_links(manifest)
    if raw_by_id is None:
        raw_by_id = _refresh_sequence(manifest, started, cancelled)
    with prefetch_images(files, raw_by_id, cache, root, cancelled, progress) as downloads:
        for index, (data, saved_digest) in downloads:
            check_cancelled(cancelled)
            frame = files[index]
            header = validated_header(data, frame)
            dimensions = (header["NAXIS1"], header["NAXIS2"])
            if shape and dimensions != shape:
                raise ValueError("This LCO sequence mixes image dimensions. Import a consistent observation instead.")
            shape = dimensions
            memory = memory_required(len(files), *dimensions)
            resources = check_import_space(root, len(files), *dimensions, downloaded=len(provenance) + 1,
                                           total_bytes=total + len(data), written_bytes=cache.written_bytes)
            resources["memory_bytes"] = memory
            total += len(data)
            name = "science/" + frame["filename"]
            digest = saved_digest if saved_digest is not None else hashlib.sha256(data).hexdigest()
            if saved_digest is None:
                cache.write(frame, data, digest)
            #reuse only unchanged verified headers
            if len(header) <= remaining_cards:
                headers[cache.verified[name][0]] = header
                remaining_cards -= len(header)
            provenance[index] = {**frame, "path": name, "bytes": len(data), "sha256": digest}
            del data
    check_cancelled(cancelled)
    cache.publish({**manifest, "files": [provenance[i] for i in range(len(files))], "resources": resources,
                   "imported_at": datetime.now(timezone.utc).isoformat()})
    return headers
