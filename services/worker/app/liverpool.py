"""public final calibrated liverpool sequences"""
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import hashlib
import io
import json
import math
from pathlib import Path
import re
from threading import Lock
import time
from urllib.parse import urljoin, urlparse

import requests
from astropy.io import fits

from .executions import check_cancelled

#use public entry point not old endpoint
SOURCE = "https://telescope.ljmu.ac.uk"
SEARCH = SOURCE + "/cgi-bin/lt_search"
PUBLIC_HOSTS = {"telescope.ljmu.ac.uk", "telescope.livjm.ac.uk"}
MANIFEST = "liverpool-source.json"
NAME = re.compile(r"[qh]_e_\d{8}_\d+_\d+_\d+_1\.fits(?:\.gz)?")
#rise nights hold up to 18000 frames
MAX_FRAMES = 20_000
MAX_FILE = 96 * 1024**2
MAX_HEADER_CARDS = 100_000
LOCK = Lock()


class ArchiveUnavailable(ValueError):
    """temporary failure pauses indexing keeps saved rows"""


def query(target, night, instrument):
    target = target.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+'()\-]{2,79}", target):
        raise ValueError("Enter a planet or host star.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", night) or not 2004 <= date.fromisoformat(night).year <= 2100:
        raise ValueError("Choose a valid observing night.")
    if instrument not in {"RISE", "IO:O"}:
        raise ValueError("Choose RISE or IO:O.")
    return {"target": target, "night": night, "instrument": instrument}


def public_url(url):
    absolute = urljoin(SOURCE, url)
    parsed = urlparse(absolute)
    match = re.fullmatch(r"/archive/scratch/[0-9]+/([A-Za-z0-9_-]+)/Pub/([^/]+)", parsed.path)
    if (parsed.scheme != "https" or parsed.netloc not in PUBLIC_HOSTS or parsed.query or parsed.fragment
            or not match or not NAME.fullmatch(match[2])):
        raise ValueError("Liverpool returned an invalid public image link.")
    return absolute, match[1], match[2]


class Results(HTMLParser):
    def __init__(self):
        super().__init__()
        self.pre = False
        self.text = []
        self.link = None
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == "pre":
            self.pre, self.text, self.link = True, [], None
        if self.pre and tag == "a":
            href = dict(attrs).get("href", "")
            if href.endswith((".fits", ".fits.gz")):
                self.link = href

    def handle_data(self, data):
        if self.pre:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "pre":
            if self.link:
                self.rows.append((self.link, "".join(self.text).strip()))
            self.pre = False


def parse_listing(html, search, *, limit=MAX_FRAMES):
    if "Failed to create user directory" in html and ("Permission denied" in html or "EACCES" in html):
        raise ArchiveUnavailable("Liverpool could not prepare download links. Try again later.")
    if "No space left on device" in html or "ENOSPC" in html:
        raise ArchiveUnavailable("Liverpool's archive is out of temporary storage. Try again later.")
    count = re.search(r"Search returned\s+(\d+)\s+frames", html, re.I)
    if not count:
        if "The search criteria provided did not match any LT observations." in html:
            return [], False
        raise ArchiveUnavailable("Liverpool search is unavailable. Try again later.")
    parser = Results()
    parser.feed(html)
    #malformed rows must not look complete
    if len(parser.rows) != int(count[1]):
        raise ArchiveUnavailable("Liverpool returned an incomplete frame list. Try again later.")
    frames = []
    for link, line in parser.rows:
        #skip engineering quick look frames
        if not search.get("night") and re.fullmatch(r"/archive/scratch/[0-9]+/[A-Za-z0-9_-]+/Pub/h_q_\d{8}_\d+_\d+_\d+_1\.fits(?:\.gz)?", link):
            continue
        url, proposal, filename = public_url(link)
        match = re.fullmatch(r"(\S+)\s+(Rise|IO:O)\s+1\s+([0-9.]+)\s+(\S+)\s+(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})\s+(.+)", line)
        if not match or match[1] + ".fits" != filename.removesuffix(".gz"):
            raise ValueError("Liverpool returned an unreadable frame list.")
        _, camera, exposure, band, day, clock, target = match.groups()
        night = datetime.strptime(filename.split("_")[2], "%Y%m%d").date().isoformat()
        camera = camera.upper()
        exposure = float(exposure)
        if (search.get("night") and night != search["night"] or camera != search["instrument"]
                or search.get("start") and not search["start"] <= night < search["end"]
                or not math.isfinite(exposure) or exposure <= 0):
            raise ValueError("Liverpool returned frames outside the selected night or instrument.")
        frames.append({"id": filename, "filename": filename, "url": url, "proposal": proposal,
                       "night": night, "camera": camera, "exposure": exposure, "filter": band,
                       "observed_at": day + "T" + clock + "Z", "target": target.strip()})
    if len({f["filename"] for f in frames}) != len(frames):
        raise ValueError("Liverpool returned duplicate frames. Try again.")
    return frames, len(parser.rows) >= limit


def sequence_id(files):
    stable = [{k: v for k, v in frame.items() if k != "url"} for frame in files]
    return hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()


def group_runs(frames, search, truncated=False):
    groups = {}
    for frame in frames:
        #different proposals and filters are not interchangeable
        scope = frame["proposal"] + ":" + frame["filename"].split("_")[3]
        key = (frame["target"], frame["night"], frame["camera"], frame["filter"], frame["exposure"], scope)
        groups.setdefault(key, []).append(frame)
    runs = []
    for (target, night, camera, band, exposure, scope), files in groups.items():
        files.sort(key=lambda f: (f["observed_at"], f["filename"]))
        identity = sequence_id(files)
        from .liverpool_metadata import exposure_error, listing_filter_error
        error = "Too many frames. Use the source archive for this night." if truncated else listing_filter_error(camera, band, night)
        error = error or exposure_error(camera, files[0]["observed_at"][:10], exposure)
        if len(files) < 10:
            error = "Fewer than 10 frames in this sequence."
        runs.append({"id": identity, "provider": "liverpool", "target": target, "night": night,
                     "telescope": "Liverpool Telescope", "site": "ORM", "camera": camera, "filter": band,
                     "exposure": exposure, "dataset_scope": scope, "frames": len(files), "darks": 0,
                     "calibrated": True, "start": files[0]["observed_at"], "end": files[-1]["observed_at"],
                     "science_files": [f["filename"] for f in files], "files": files, "import_error": error,
                     "query": {"target": target, "night": night, "instrument": camera}})
    return sorted(runs, key=lambda r: (r["start"], r["camera"], r["filter"]), reverse=True)


def read_response(response, limit, cancelled=None):
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("Liverpool did not return the requested data.")
    content, total, started = [], 0, time.monotonic()
    for chunk in response.iter_content(256 * 1024):
        check_cancelled(cancelled)
        total += len(chunk)
        if total > limit or time.monotonic() - started > 90:
            raise ValueError("Liverpool response exceeded the download limit.")
        content.append(chunk)
    return b"".join(content)


HEADER_BYTES = 256 * 1024


def read_header(run):
    """first frame header from file start"""
    import zlib
    frame = run["files"][0]
    url, _, _ = public_url(frame["url"])
    with requests.get(url, stream=True, timeout=(10, 30), allow_redirects=False,
                      headers={"Range": f"bytes=0-{HEADER_BYTES - 1}"}) as response:
        if response.status_code not in (200, 206):
            raise ValueError("Liverpool header unavailable.")
        headers = getattr(response, "headers", {})
        length = None
        if headers.get("Content-Encoding", "identity").lower() == "identity":
            if response.status_code == 206:
                span = re.fullmatch(r"bytes 0-(\d{1,9})/(\d{1,9})", headers.get("Content-Range", ""))
                if span and int(span[1]) < int(span[2]):
                    length = int(span[2])
            elif re.fullmatch(r"\d{1,9}", headers.get("Content-Length", "")):
                length = int(headers["Content-Length"])
        data = b""
        for chunk in response.raw.stream(64 * 1024, decode_content=False):
            data += chunk
            if len(data) >= HEADER_BYTES:
                break
    if frame["filename"].endswith(".gz"):
        data = zlib.decompressobj(zlib.MAX_WBITS | 16).decompress(data, 64 * 2880)
    header = fits.Header.fromstring(data.decode("ascii", "replace"))
    if run.get("id") and length and length <= MAX_FILE:
        archive.remember_dimensions(run["id"], length, header.get("NAXIS1"), header.get("NAXIS2"))
    return header


def header_error(run, read=read_header):
    """why a sequence cannot be imported"""
    from .liverpool_metadata import validate_header
    try:
        header = read(run)
        if "SIMPLE" not in header or "NAXIS" not in header:
            return False, None
    except Exception:
        return False, None  #unread header is not a verdict
    try:
        validate_header(header)
    except ValueError as error:
        return True, str(error)
    return True, None


class Archive:
    def __init__(self):
        self.cache, self.lock = OrderedDict(), Lock()
        self.dimensions = OrderedDict()
        self.on_listing = None  #saved index keeps live read results

    def remember_dimensions(self, run_id, length, width, height):
        if not all(type(value) is int and 0 < value <= 65536 for value in (width, height)):
            return
        with self.lock:
            self.dimensions[run_id] = (time.monotonic(), length, width, height)
            self.dimensions.move_to_end(run_id)
            if len(self.dimensions) > 128:
                self.dimensions.popitem(last=False)

    def first_image(self, run_id):
        with self.lock:
            saved = self.dimensions.get(run_id)
        return saved[1:] if saved and time.monotonic() - saved[0] < 120 else None

    def listing(self, target, night, instrument, *, fresh=False, selected=""):
        search = query(target, night, instrument)
        key = tuple(search.values())
        if selected and not re.fullmatch(r"[a-f0-9]{64}", selected):
            raise ValueError("Choose a Liverpool sequence from the results.")
        #keep one complete night in memory
        with self.lock:
            saved = self.cache.get(key)
        if not fresh and saved and time.monotonic() - saved[0] < 120:
            fetched, result, checked = saved
            if not selected and all(run["id"] in checked for run in result["runs"]):
                return result
        else:
            frames, truncated = self.scan(instrument, night, (date.fromisoformat(night) + timedelta(days=1)).isoformat(),
                                          target=target, limit=MAX_FRAMES)
            result = {"runs": group_runs(frames, search, truncated), "truncated": truncated, "query": search,
                      "source_url": SOURCE + "/DataProd/", "fetched_at": datetime.now(timezone.utc).isoformat()}
            fetched, checked = time.monotonic(), set()
        #copy on write for checked rows
        checked = checked.copy()
        runs = []
        for original in result["runs"]:
            run = original
            if (not selected or run["id"] == selected) and run["id"] not in checked:
                if not run["import_error"] and run["files"]:
                    screened, message = header_error(run)
                    if screened:
                        run = {**run, "header_error": message, "import_error": message}
                checked.add(run["id"])
            runs.append(run)
        result = {**result, "runs": runs}
        with self.lock:
            current = self.cache.get(key)
            if not current or current is saved or current[0] < fetched:
                self.cache[key] = (fetched, result, checked)
                while len(self.cache) > 8:
                    self.cache.popitem(last=False)
        if selected:
            return {**result, "runs": [run for run in runs if run["id"] == selected]}
        if self.on_listing:
            try:
                self.on_listing(result)
            except Exception:
                pass  #index is optional and listing complete
        return result

    def scan(self, instrument, start, end, *, target="", targets=None, limit=1000):
        if instrument not in {"IO:O", "RISE"} or not date(2004, 1, 1) <= date.fromisoformat(start) < date.fromisoformat(end) <= date(2101, 1, 1):
            raise ValueError("Invalid Liverpool search window.")
        if target:
            query(target, start, instrument)
        if targets is not None:
            if target or not isinstance(targets, list) or not 1 <= len(targets) <= 64:
                raise ValueError("Invalid Liverpool host aliases.")
            #archive treats pipe as or
            target = "|".join(query(name, start, instrument)["target"] for name in targets)
        if type(limit) is not int or not 1 <= limit <= MAX_FRAMES:
            raise ValueError("Invalid Liverpool result limit.")
        payload = {"telescope": "lt", "targname": target, "instrument": "Rise" if instrument == "RISE" else instrument,
                   "obstype": "expose", "redlevel": "1", "date": f">{start} 12:00:00 <{end} 12:00:00", "datetype": "date",
                   "max_rows": str(limit), "sortby1": "date", "boxtype": "none", "equinox": "j2000",
                   "co1type": "equ", "co2type": "equ",
                   **{key: "on" for key in ("x_targname", "x_instrum", "x_date", "x_exptime", "x_imfilter", "x_public", "x_redlevel")}}
        try:
            with requests.post(SEARCH, data=payload, stream=True, timeout=(10, 120), allow_redirects=False) as response:
                html = read_response(response, 16 * 1024**2).decode("utf-8")
        except (requests.RequestException, UnicodeError) as error:
            raise ArchiveUnavailable("Liverpool search is unavailable. Try again later.") from error
        return parse_listing(html, {"instrument": instrument, "start": start, "end": end, "target": target}, limit=limit)

    def select(self, run_id, search, *, fresh=False):
        run = next((r for r in self.listing(**search, fresh=fresh, selected=run_id)["runs"] if r["id"] == run_id), None)
        if not run:
            raise ValueError("This Liverpool sequence changed. Search again.")
        if run["import_error"]:
            raise ValueError(run["import_error"])
        return run


archive = Archive()


def validate_image(data, expected, *, single_images=None):
    from .liverpool_metadata import validate_header
    #check gzip expansion before decoding
    import gzip
    try:
        if expected["filename"].endswith(".gz"):
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as source:
                raw = source.read(MAX_FILE + 1)
        else:
            raw = data
    except (OSError, EOFError) as error:
        raise ValueError("Liverpool returned a damaged image. Retry the import.") from error
    if len(raw) > MAX_FILE:
        raise ValueError("Liverpool image exceeds the supported size.")
    try:
        hdus = fits.open(io.BytesIO(raw), memmap=False)
    except (OSError, ValueError) as error:
        raise ValueError("Liverpool returned an unreadable FITS image. Retry the import.") from error
    with hdus:
        if len(hdus) != 1 or hdus[0].header.get("NAXIS") != 2:
            raise ValueError("Choose final calibrated Liverpool imaging data.")
        layout = hdus[0].fileinfo()
        if len(raw) < layout["datLoc"] + layout["datSpan"]:
            raise ValueError("Liverpool returned an incomplete image. Retry the import.")
        header = hdus[0].header
        validate_header(header)
        expected_filters = {band.upper() for band in expected["filter"].split(",")}
        actual_filters = {str(header.get(key, "")).strip().upper() for key in ("FILTER1", "FILTER2", "FILTER3") if str(header.get(key, "")).strip() and str(header.get(key, "")).strip().upper() != "DUMMY"}
        expected_filters.discard("DUMMY")
        if expected_filters != actual_filters:
            raise ValueError("A Liverpool image has a different filter configuration.")
        if (str(header.get("INSTRUME", "")).strip().upper() != expected["camera"]
                or str(header.get("PROPID", "")).strip() != expected["proposal"]
                or str(header.get("OBJECT", "")).strip() != expected["target"]
                or str(header.get("EXPID", "")) != expected["filename"].removesuffix(".gz").removesuffix("_1.fits") + "_0"
                or abs(float(header["EXPTIME"]) - expected["exposure"]) > .051
                or abs((datetime.fromisoformat(header["DATE-OBS"]).replace(tzinfo=timezone.utc)
                       - datetime.fromisoformat(expected["observed_at"].replace("Z", "+00:00"))).total_seconds()) >= 1):
            raise ValueError("A Liverpool image does not match the selected sequence.")
        #gzip trailer counts the last member
        if (single_images is not None and expected["filename"].endswith(".gz") and header.get("SIMPLE") is True
                and len(raw) == layout["datLoc"] + layout["datSpan"] == int.from_bytes(data[-4:], "little")):
            single_images.add(expected["filename"])
        return header


DOWNLOAD_ATTEMPTS, DOWNLOAD_WAITS = 4, (2, 5, 15)


def download_links(files, expected_id):
    if not files or sequence_id(files) != expected_id:
        raise ValueError("The Liverpool frame list does not match the selected sequence.")
    links = []
    for frame in files:
        url, proposal, filename = public_url(frame["url"])
        if (proposal, filename) != (frame["proposal"], frame["filename"]):
            raise ValueError("A Liverpool download link does not match the selected frame.")
        links.append(url)
    return links


def import_archive(root: Path, progress, cancelled):
    if not (root / MANIFEST).is_file() or (root / "dataset/liverpool-provenance.json").is_file():
        return
    while not LOCK.acquire(timeout=.25):
        check_cancelled(cancelled)
        progress(3, "Waiting for another Liverpool import")
    try:
        manifest = json.loads((root / MANIFEST).read_text())
        files = manifest["files"]
        links = download_links(files, manifest["id"])
        renew_lock, renew_failure = Lock(), None
        from .lco_downloads import DownloadCache
        from .archive_inputs import primary_receipt
        from .lco_resources import check_import_space
        cache = DownloadCache(root, manifest, provider="liverpool")
        provenance, total, shape, setup = {}, 0, None, None
        checks, remaining_cards = {}, MAX_HEADER_CARDS
        single_images = set()
        from .archive_downloads import completed_downloads
        progress_lock = Lock()

        def report(action):
            with progress_lock:
                count = len(provenance)
                progress(3 + 12 * count // len(files), f"{action} Liverpool FITS {count} of {len(files)}")

        def renew(expired, stopped):
            nonlocal links, renew_failure
            with renew_lock:
                check_cancelled(stopped)
                if renew_failure:
                    raise renew_failure
                if links is expired:
                    try:
                        fresh = archive.select(manifest["id"], manifest["query"], fresh=True)
                        renewed = download_links(fresh["files"], manifest["id"])
                    except ValueError as error:
                        renew_failure = error
                        raise
                    links = renewed
                return links

        def fetch(index, session, stopped):
            check_cancelled(stopped)
            frame = files[index]
            saved = cache.read_verified(frame, MAX_FILE)
            if saved:
                return saved
            current, renewed, attempt = links, False, 0
            #retry dropped connections in long nights
            while True:
                try:
                    with session.get(current[index], stream=True, timeout=(10, 30), allow_redirects=False) as response:
                        data = read_response(response, MAX_FILE, stopped)
                    return data, None
                except requests.RequestException as error:
                    status = getattr(getattr(error, "response", None), "status_code", None)
                    if status in (403, 404, 410) and not renewed:
                        report("Retrying")
                        current = renew(current, stopped)
                        renewed = True
                        continue
                    refused = status is not None and 400 <= status < 500 and status not in (408, 429)
                    if refused or attempt == DOWNLOAD_ATTEMPTS - 1:
                        raise ArchiveUnavailable("Liverpool could not deliver the next FITS frame.") from error
                report("Retrying")
                if stopped.wait(DOWNLOAD_WAITS[attempt]):
                    check_cancelled(stopped)
                attempt += 1

        report("Downloading")
        with completed_downloads(len(files), fetch, requests.Session, cancelled, check_first=True) as downloads:
            for index, (data, saved_digest) in downloads:
                check_cancelled(cancelled)
                frame = files[index]
                digest = saved_digest or hashlib.sha256(data).hexdigest()
                header = validate_image(data, frame, single_images=single_images)
                dimensions = (header["NAXIS1"], header["NAXIS2"])
                signature = tuple(header.get(k) for k in ("INSTRUME", "DETECTOR", "FILTER1", "FILTER2", "FILTER3", "CCDXBIN", "CCDYBIN"))
                if shape and (shape != dimensions or setup != signature):
                    raise ValueError("Liverpool sequence mixes detector configurations. No frames were skipped.")
                shape, setup = dimensions, signature
                total += len(data)
                #browser reductions only budget the download
                check_import_space(root, len(files), *shape, downloaded=len(provenance) + 1,
                                   total_bytes=total, written_bytes=cache.written_bytes)
                if saved_digest is None:
                    cache.write(frame, data, digest)
                name = "science/" + frame["filename"]
                #recheck identity before using validated headers
                if header.get("SIMPLE") is True and len(header) <= remaining_cards:
                    checks[cache.verified[name][0]] = (header, None)
                    remaining_cards -= len(header)
                provenance[index] = {**{k: v for k, v in frame.items() if k != "url"},
                                     "path": name, "bytes": len(data), "sha256": digest}
                del data
                report("Checking saved" if saved_digest else "Downloading")
        check_cancelled(cancelled)
        #keep the original observation order
        published = [provenance[i] for i in range(len(files))]
        cache.publish({**{k: v for k, v in manifest.items() if k not in {"files", "gzip_primary_sha256"}},
                       "files": published,
                       **({"gzip_primary_sha256": primary_receipt(published)} if len(single_images) == len(files) else {}),
                       "imported_at": datetime.now(timezone.utc).isoformat()})
        return checks
    except ArchiveUnavailable as error:
        raise ValueError(f"{error} Verified {len(provenance):,} of {len(files):,} frames. Retry; completed frames are saved.") from error
    finally:
        LOCK.release()
