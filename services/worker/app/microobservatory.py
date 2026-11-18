"""Bounded imports of original FITS from the public MicroObservatory directory."""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import shutil
import time
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from threading import Event, Lock
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from astropy.io import fits

from .executions import check_cancelled

DIRECTORY = "https://waps.cfa.harvard.edu/microobservatory/MOImageDirectory/ImageDirectory.php?SortBy=Date&SortPos=DESC&SearchFor=ExoPlanets&Type=Object&SortRange=30"
FILE_ROOT = "https://mo-www.cfa.harvard.edu/ImageDirectory/"
MANIFEST = "microobservatory-source.json"
MAX_FILE = 32 * 1024**2
MAX_DIRECTORY = 16 * 1024**2
# File names have whole-second precision and can be assigned just before the
# exposure header. Allow the adjacent second, including its fractional part.
# Scientific timing still comes from the unchanged original FITS header.
MAX_TIMESTAMP_SKEW = 2.0


def safe_file(url: str) -> bool:
    parsed = urlparse(url)
    return (url.startswith(FILE_ROOT) and parsed.netloc == "mo-www.cfa.harvard.edu"
            and not parsed.query and not parsed.fragment
            and re.fullmatch(r"/ImageDirectory/[A-Za-z0-9_-]{1,100}\.FITS", parsed.path) is not None)


def frame_time(name: str, listed: datetime) -> datetime:
    """The frame's UT: the file name's YYMMDDhhmmss when it carries one close to the listed time.

    The directory renders Eastern local time back to UT and misreads the repeated
    hour when daylight saving ends, listing those frames an hour late. File names
    and FITS headers keep the true UT second.
    """
    digits = re.search(r"(\d{12})$", name)
    if not digits:
        return listed
    try:
        named = datetime.strptime(digits.group(1), "%y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return listed
    return named if abs((named - listed).total_seconds()) <= 2 * 3600 else listed


@dataclass(frozen=True)
class Image:
    url: str
    observed_at: str
    camera: str
    exposure: float
    filter: str
    target: str
    telescope: str
    site: str
    night: str
    dark: bool


class DirectoryParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inside = False
        self.cells = None
        self.cell = None
        self.links = []
        self.images = []
        self.rows = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "tbody" and attrs.get("id") == "data_view_body":
            self.inside = True
        if not self.inside:
            return
        if tag == "tr":
            self.cells, self.links = [], []
        elif tag == "td" and self.cells is not None:
            self.cell = []
        elif tag == "a" and self.cells is not None:
            self.links.append(attrs.get("href", ""))

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == "td" and self.cell is not None:
            self.cells.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.cells is not None:
            self.rows += 1
            c = self.cells
            self.cells = None
            if len(c) < 12:
                raise ValueError("MicroObservatory's directory format changed. Try again later.")
            # Only supported sites have an unambiguous local observing night.
            zone = {"AZ": "America/Phoenix", "MA": "America/New_York"}.get(c[9])
            if zone is None:
                return
            urls = [url for url in self.links if safe_file(url)]
            if len(urls) != 1:
                raise ValueError("MicroObservatory's FITS links changed. Try again later.")
            if urls[0].rsplit("/", 1)[-1] != c[0] + ".FITS":
                raise ValueError("MicroObservatory's image names and download links disagree.")
            try:
                stamp = datetime.strptime(c[1], "%d-%b-%Y %H:%M:%S").replace(tzinfo=timezone.utc)
                exposure = float(c[5])
                if not math.isfinite(exposure) or not 0 < exposure <= 86400:
                    raise ValueError()
            except ValueError as exc:
                raise ValueError("MicroObservatory returned an unreadable observation date or exposure.") from exc
            stamp = frame_time(c[0], stamp)
            night = (stamp.astimezone(ZoneInfo(zone)) - timedelta(hours=12)).date().isoformat()
            dark = c[0].lower().startswith("dark-")
            if not dark and c[7].lower() == "calibration":
                return
            self.images.append(Image(urls[0], stamp.isoformat(), c[4], exposure, c[6], c[7], c[8], c[9], night, dark))
        elif tag == "tbody" and self.inside:
            self.inside = False


def parse_directory(html: str) -> list[Image]:
    parser = DirectoryParser()
    parser.feed(html)
    if 'id="data_view_body"' not in html:
        raise ValueError("MicroObservatory's observation listing is unavailable. Try again later.")
    unique = {image.url: image for image in parser.images}
    if len(unique) != len(parser.images):
        raise ValueError("MicroObservatory returned duplicate image links.")
    return list(unique.values())


def group_runs(images: list[Image]) -> list[dict]:
    groups = {}
    for image in images:
        if not image.dark:
            key = (image.night, image.target, image.telescope, image.site, image.camera, image.exposure, image.filter)
            groups.setdefault(key, []).append(image)
    runs = []
    for key, science in groups.items():
        science.sort(key=lambda image: image.observed_at)
        first = science[0]
        darks = sorted((image for image in images if image.dark and
                        (image.night, image.telescope, image.site, image.camera, image.exposure) ==
                        (first.night, first.telescope, first.site, first.camera, first.exposure)), key=lambda image: image.observed_at)
        files = [asdict(image) for image in science + darks]
        run_id = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        runs.append({"id": run_id, "target": first.target, "night": first.night, "telescope": first.telescope,
                     "site": first.site, "camera": first.camera, "exposure": first.exposure, "filter": first.filter,
                     "start": first.observed_at, "end": science[-1].observed_at, "frames": len(science),
                     "darks": len(darks), "files": files})
    return sorted(runs, key=lambda run: run["start"], reverse=True)


def read_response(response, limit: int, cancelled: Event | None = None) -> bytes:
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("MicroObservatory redirected or did not return a complete file.")
    chunks, size = [], 0
    for chunk in response.iter_content(64 * 1024):
        check_cancelled(cancelled)
        size += len(chunk)
        if size > limit:
            raise ValueError("MicroObservatory's response exceeds the import size limit.")
        chunks.append(chunk)
    return b"".join(chunks)


def archive_file_limit():
    return min(599, int(os.environ.get("EXOPLANET_WORLD_MAX_ARCHIVE_FILES", os.environ.get("EXORELAY_MAX_ARCHIVE_FILES", "600"))) - 1)


class Archive:
    def __init__(self):
        self.lock = Lock()
        self.updated = 0.0
        self.runs = []
        self.fetched_at = None

    def listing(self):
        with self.lock:
            if time.monotonic() - self.updated > 300 or self.fetched_at is None:
                try:
                    with requests.get(DIRECTORY, stream=True, timeout=(5, 25), allow_redirects=False) as response:
                        runs = group_runs(parse_directory(read_response(response, MAX_DIRECTORY).decode("utf-8")))
                except requests.RequestException as exc:
                    raise ValueError("MicroObservatory’s image directory is unavailable at its source. Please check again later.") from exc
                self.runs = runs
                self.updated = time.monotonic()
                self.fetched_at = datetime.now(timezone.utc).isoformat()
            max_files = archive_file_limit()
            return {"runs": [{**({"import_error": f"This dataset exceeds the {max_files}-file import limit."} if len(run["files"]) > max_files else {}),
                              **{k: v for k, v in run.items() if k != "files"},
                              "science_files": [image["url"].rsplit("/", 1)[-1] for image in run["files"] if not image["dark"]]}
                             for run in self.runs],
                    "fetched_at": self.fetched_at, "source_url": DIRECTORY}

    def select(self, run_id: str):
        self.listing()
        with self.lock:
            for run in self.runs:
                if run["id"] == run_id:
                    max_files = archive_file_limit()
                    if len(run["files"]) > max_files:
                        raise ValueError("This observation has too many files for one import.")
                    return {**run, "source_url": DIRECTORY, "listed_at": self.fetched_at}
        raise ValueError("This observation changed or expired. Refresh the archive and choose it again.")


archive = Archive()


def import_archive(root: Path, progress, cancelled: Event) -> None:
    """Keep the selected manifest for retries; publish the ZIP atomically."""
    source = root / MANIFEST
    destination = root / "microobservatory.zip"
    if not source.is_file() or destination.is_file():
        return
    manifest = json.loads(source.read_text())
    # Manifests saved before the file-name rule may still carry the directory's late hour.
    files = [{**image, "observed_at": frame_time(image["url"].rsplit("/", 1)[-1].removesuffix(".FITS"), datetime.fromisoformat(image["observed_at"])).isoformat()}
             for image in manifest["files"]]
    temporary = root / ".microobservatory-downloading"
    max_bytes = min(int(os.environ.get("EXOPLANET_WORLD_MAX_UPLOAD_BYTES", os.environ.get("EXORELAY_MAX_UPLOAD_BYTES", str(1024**3)))),
                    int(os.environ.get("EXOPLANET_WORLD_MAX_UNPACKED_BYTES", os.environ.get("EXORELAY_MAX_UNPACKED_BYTES", str(2 * 1024**3)))))
    total = 0
    provenance = []
    started = time.monotonic()
    from .browser_import import start_zip, zip_progress
    transfer_token = start_zip(root)
    try:
        from .archive_downloads import ordered_downloads

        def fetch(index, session, stopped):
            check_cancelled(stopped)
            if shutil.disk_usage(root).free < 1024**3:
                raise ValueError("The server needs more free storage to import this observation.")
            if time.monotonic() - started > 1200:
                raise ValueError("The import took too long. Retry this observation.")
            url = files[index]["url"]
            if not safe_file(url):
                raise ValueError("The observation contains an unsupported image link.")
            for attempt in range(2):
                check_cancelled(stopped)
                try:
                    with session.get(url, stream=True, timeout=(5, 25), allow_redirects=False) as response:
                        return read_response(response, min(MAX_FILE, max_bytes), stopped)
                except requests.RequestException as exc:
                    if attempt:
                        raise ValueError(f"Could not download {url.rsplit('/', 1)[-1]}. Retry the import; no frames were skipped.") from exc

        with ordered_downloads(len(files), fetch, requests.Session, cancelled) as downloads, \
                zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED) as bundle:
            for index, data in enumerate(downloads):
                check_cancelled(cancelled)
                image = files[index]
                url = image["url"]
                if shutil.disk_usage(root).free < 1024**3 + 2 * total:
                    raise ValueError("The server needs more free storage to import this observation.")
                progress(3 + int(12 * index / len(files)), f"Downloading FITS {index + 1} of {len(files)}")
                if total + len(data) > max_bytes:
                    raise ValueError("The selected observation exceeds the import size limit.")
                if not data or not data.startswith(b"SIMPLE  ="):
                    raise ValueError("MicroObservatory returned an empty or invalid FITS file. Retry the import.")
                with fits.open(io.BytesIO(data)) as hdus:
                    hdus.verify("exception")
                    if hdus[0].header.get("NAXIS") != 2 or hdus[0].data is None:
                        raise ValueError("MicroObservatory returned an unsupported FITS image.")
                    header = hdus[0].header
                    timestamp = datetime.fromisoformat(str(header.get("UT-OBS", header.get("DATE-OBS", ""))).replace("Z", "+00:00"))
                    if timestamp.tzinfo is None:
                        timestamp = timestamp.replace(tzinfo=timezone.utc)
                    if abs((timestamp - datetime.fromisoformat(image["observed_at"])).total_seconds()) > MAX_TIMESTAMP_SKEW:
                        raise ValueError(f"The FITS timestamp in {url.rsplit('/', 1)[-1]} differs from the selected observation by more than two seconds.")
                    expected_target = image["dark"] or str(header.get("OBJECT", "")).strip() == image["target"]
                    if (not expected_target or image["dark"] != str(header.get("OBJECT", "")).lower().startswith("dark-")
                            or str(header.get("TELESCOP", "")).strip() != image["telescope"]
                            or str(header.get("INSTRUME", "")).strip() != image["camera"]
                            or str(header.get("FILTER", "")).strip() != image["filter"]
                            or not math.isclose(float(header.get("EXPTIME", -1)), image["exposure"], abs_tol=0.001)):
                        raise ValueError("A downloaded FITS header does not match the selected archive observation.")
                total += len(data)
                name = ("darks/" if image["dark"] else "science/") + url.rsplit("/", 1)[-1]
                bundle.writestr(name, data)
                bundle.fp.flush()
                zip_progress(root, transfer_token, bundle.fp.tell())
                provenance.append({**image, "path": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            bundle.writestr("microobservatory-provenance.json", json.dumps({**manifest, "files": provenance,
                            "imported_at": datetime.now(timezone.utc).isoformat()}, indent=2))
        check_cancelled(cancelled)
        temporary.replace(destination)
        zip_progress(root, transfer_token, destination.stat().st_size, complete=True)
    finally:
        temporary.unlink(missing_ok=True)
