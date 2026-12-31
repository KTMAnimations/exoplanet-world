"""public raw noirlab imaging with pinned frames"""
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from copy import copy
from datetime import date, datetime, timezone
from functools import partial
import hashlib
import io
import json
import logging
import math
from pathlib import Path
import re
from statistics import median
from threading import BoundedSemaphore, Lock
import time
import warnings

import numpy as np
import requests
from astropy.io import fits

from .executions import check_cancelled
from .noirlab_metadata import (ACKNOWLEDGEMENT, BANDS, CT09M_LEGACY_FILTERS, FILTER_ERROR, GEOMETRY_ERROR,
                               LAYOUTS, PROFILES, SITES, airmass, band, filter_label, layout_for, profile_for,
                               row_layout, text)

SOURCE = "https://astroarchive.noirlab.edu"
API = SOURCE + "/api"
FIND = API + "/adv_search/find/"
MANIFEST = "noirlab-source.json"
PROVENANCE = "noirlab-provenance.json"
NAME = re.compile(r"noirlab-[a-f0-9]{32}\.fits\.fz")
MAX_FRAMES = 5000
MAX_FILE = 64 * 1024**2          #unbinned y4kcam frames are 12 23 mb
MAX_ROWS = 20_000                #one search response holds few thousand files
#group rows for lossless browser reads
RICE_TILE_ROWS = 128
#share transfers and bound decoded images
TRANSFER_LIMIT = 4
TRANSFERS = BoundedSemaphore(TRANSFER_LIMIT)
CONVERSIONS = BoundedSemaphore(2)
SUPPORTED = {("ct09m", "ccd_imager"), ("ct1m", "y4kcam"), ("soar", "soi")}
FOLDERS = {"science": "science", "bias": "bias", "dark": "darks", "flat": "flats"}
ROLES = {"object": "science", "zero": "bias", "bias": "bias", "dark": "dark",
         "flat": "flat", "dflat": "flat", "sflat": "flat", "dome flat": "flat", "sky flat": "flat"}
CALIBRATION_LIMIT = 7
STACK_PIXELS = 32_000_000        #calibration refuses group pixels above this
MINIMUM_FRAMES = 10
HOST_RADIUS = .1                 #median pointing must be near host
CORE_FIELDS = ["md5sum", "caldat", "telescope", "instrument", "obs_type", "proc_type", "prod_type", "exposure",
               "release_date", "filesize", "proposal", "ra_center", "dec_center", "seeing", "dateobs_min"]
AUX_FIELDS = {
    "ccd_imager": ["OBJECT", "DATE-OBS", "EXPTIME", "AIRMASS", "FILTERS", "FILTER1", "FILTER2", "FNAME1", "FNAME2",
                   "CCDSUM", "NAXIS1", "NAXIS2", "AMPLIST", "TRIMSEC", "BIASSEC", "TELESCOP", "INSTRUME"],
    "y4kcam": ["OBJECT", "DATE-OBS", "TIME-OBS", "EXPTIME", "SECZ", "FILTER", "FILTERID", "CCDSUM", "NAXIS1",
               "NAXIS2", "TELESCOP", "INSTRUME"],
    "soi": ["OBJECT", "DATE-OBS", "EXPTIME", "AIRMASS", "FILTERS", "FILTER1", "FILTER2", "TELESCOP", "INSTRUME"],
}
POSITION_FIELDS = ["md5sum", "telescope", "instrument", "caldat", "release_date", "ra_center", "dec_center", "exposure"]
DOWNLOAD_ATTEMPTS, DOWNLOAD_WAITS = 4, (2, 5, 15)
SEARCH_SECONDS = 600             #reuse a search ten minutes
SEARCH_ROWS = 60_000             #rows kept across saved searches
MISSING_CALIBRATION = "NOIRLab bias or flat frames are missing for this night."
TOO_FEW = "Fewer than 10 frames in this sequence."
FLAT_EXPOSURE = "A NOIRLab flat frame is saturated or underexposed. Choose another night."
#object frames mislabelled as calibrations
CALIBRATION_LABEL = re.compile(r"(?:^|[^a-z])(?:d|dome|sky|tw|twilight)?[_\s-]?(?:flat|bias|zero|dark)", re.I)
NOT_PUBLIC = "This NOIRLab file is not public yet."


class ArchiveUnavailable(ValueError):
    """temporary failure pauses indexing keeps saved rows"""


class ArchiveReadTimeout(ArchiveUnavailable):
    """one request stalled awaiting data"""


class DamagedImage(ValueError):
    """bytes received are not complete archive file"""


class UnusableFrame(ValueError):
    """calibration frame unfit for its role"""


def retrieve_url(md5):
    return f"{API}/retrieve/{md5}/"


def filename(md5):
    return f"noirlab-{md5}.fits.fz"


def run_id(md5s):
    return hashlib.sha256("\n".join(sorted(md5s)).encode()).hexdigest()


def _covers_sequence(layout, sequence):
    #partial detectors require verified sky coverage
    return LAYOUTS.get(layout, {}).get("verified_sequence", sequence) == sequence


def read_response(response, limit, cancelled=None, *, seconds=180):
    if response.status_code != 200:
        response.raise_for_status()
        raise ArchiveUnavailable("NOIRLab did not return the requested data.")
    if int(response.headers.get("Content-Length") or 0) > limit:
        raise ValueError("NOIRLab response exceeded the download limit.")
    content, total, started = [], 0, time.monotonic()
    for chunk in response.iter_content(256 * 1024):
        check_cancelled(cancelled)
        total += len(chunk)
        if total > limit:
            raise ValueError("NOIRLab response exceeded the download limit.")
        if time.monotonic() - started > seconds:
            raise ArchiveUnavailable("NOIRLab is responding too slowly. Try again later.")
        content.append(chunk)
    return b"".join(content)


class Client:
    """archive requests with budget hook"""

    def __init__(self, session_factory=requests.Session):
        self.session_factory = session_factory
        self.headers = OrderedDict()
        self.searches = OrderedDict()
        self.lock = Lock()
        self.on_request = None
        self.selection_deadline = None

    def for_selection(self):
        #share caches without changing background requests
        selected = copy(self)
        if self.on_request is None:
            selected.selection_deadline = time.monotonic() + 80
        return selected

    def _request(self, session, method, url, **arguments):
        #retry stalled metadata before web timeout
        limits = (20, 20, 60) if self.selection_deadline is not None else (60,)
        for attempt, read in enumerate(limits, 1):
            connect = 10
            if self.selection_deadline is not None:
                remaining = self.selection_deadline - time.monotonic()
                if remaining <= 1:
                    raise ArchiveReadTimeout("NOIRLab is responding too slowly. Try again later.")
                connect = min(connect, remaining / 3)
                read = min(remaining - connect, read)
            try:
                return session.request(method, url, stream=True, timeout=(connect, read), allow_redirects=False, **arguments)
            except requests.ReadTimeout:
                if attempt == len(limits):
                    raise

    def _call(self, method, url, *, session=None, **arguments):
        if self.on_request:
            self.on_request()
        try:
            with (self.session_factory() if session is None else nullcontext(session)) as session:
                with self._request(session, method, url, **arguments) as response:
                    if response.status_code == 429 or response.status_code >= 500:
                        raise ArchiveUnavailable("NOIRLab's archive is unavailable. Try again later.")
                    if response.status_code == 400:
                        raise ValueError("NOIRLab rejected the archive search.")
                    if response.status_code in (403, 404):
                        raise ValueError("NOIRLab has no public record of this file.")
                    seconds = self.selection_deadline - time.monotonic() if self.selection_deadline is not None else 180
                    data = read_response(response, 96 * 1024**2, seconds=seconds)
            return json.loads(data)
        except requests.ReadTimeout as error:
            raise ArchiveReadTimeout("NOIRLab is responding too slowly. Try again later.") from error
        except requests.RequestException as error:
            raise ArchiveUnavailable("NOIRLab's archive is unavailable. Try again later.") from error
        except (UnicodeError, json.JSONDecodeError) as error:
            raise ArchiveUnavailable("NOIRLab returned an unreadable response. Try again later.") from error

    def find(self, search, outfields, limit=1000):
        """adv_search find over files"""
        if type(limit) is not int or not 1 <= limit <= MAX_ROWS or not search or not outfields:
            raise ValueError("Invalid NOIRLab search.")
        #queue retries must not research
        key = json.dumps([search, list(outfields), limit], sort_keys=True, default=str)
        with self.lock:
            saved = self.searches.pop(key, None)
            if saved and time.monotonic() - saved[0] < SEARCH_SECONDS:
                self.searches[key] = saved
                return [dict(row) for row in saved[1]], saved[2]
        data = self._call("POST", f"{FIND}?rectype=file&limit={limit}", json={"outfields": list(outfields), "search": search})
        if not isinstance(data, list) or not data or not isinstance(data[0], dict) or "PARAMETERS" not in data[0]:
            raise ArchiveUnavailable("NOIRLab returned an unreadable search result. Try again later.")
        rows = data[1:]
        if not all(isinstance(row, dict) and re.fullmatch(r"[a-f0-9]{32}", str(row.get("md5sum", ""))) for row in rows):
            raise ArchiveUnavailable("NOIRLab returned an unreadable search result. Try again later.")
        truncated = len(rows) >= limit
        with self.lock:
            self.searches[key] = (time.monotonic(), rows, truncated)
            while len(self.searches) > 1 and sum(len(item[1]) for item in self.searches.values()) > SEARCH_ROWS:
                self.searches.popitem(last=False)
        return [dict(row) for row in rows], truncated

    def position_search(self, ra, dec, radius_deg=.05, night=None):
        """raw object images near a position"""
        ra, dec, radius = float(ra), float(dec), float(radius_deg)
        if (not (math.isfinite(ra) and math.isfinite(dec) and 0 <= ra < 360 and -90 <= dec <= 90 and 0 < radius <= 1)
                or (night is not None and not valid_night(night))):
            raise ValueError("Invalid NOIRLab position search.")
        low, high = max(-90., dec - radius), min(90., dec + radius)
        width = 180. if max(abs(low), abs(high)) >= 89.9 else radius / math.cos(math.radians(max(abs(low), abs(high))))
        if width >= 180:
            spans = [(0., 360.)]
        elif ra - width < 0:
            spans = [(0., ra + width), (ra - width + 360, 360.)]
        elif ra + width >= 360:
            spans = [(ra - width, 360.), (0., ra + width - 360)]
        else:
            spans = [(ra - width, ra + width)]
        found, truncated = {}, False
        for start, end in spans:
            rows, cut = self.find([["ra_center", round(start, 7), round(end, 7)], ["dec_center", round(low, 7), round(high, 7)],
                                   ["instrument", "ccd_imager", "y4kcam", "soi"], ["proc_type", "raw"],
                                   ["obs_type", "object"], ["prod_type", "image"],
                                   *([["caldat", night, night]] if night else [])], POSITION_FIELDS, MAX_ROWS)
            truncated |= cut
            for row in rows:
                position = coordinates(row)
                if supported(row) and position and separation(position, (ra, dec)) <= radius:
                    found[row["md5sum"]] = row
        return list(found.values()), truncated

    def night_rows(self, telescope, instrument, night):
        """every raw file of one night"""
        if (telescope, instrument) not in SUPPORTED or not valid_night(night):
            raise ValueError("Invalid NOIRLab night.")
        rows, truncated = self.find([["telescope", telescope], ["instrument", instrument], ["proc_type", "raw"],
                                     ["caldat", night, night]], CORE_FIELDS + AUX_FIELDS[instrument], 2 * MAX_FRAMES)
        if truncated:
            raise ValueError("Too many frames in this NOIRLab night. Use the source archive.")
        if any(str(row.get("caldat")) != night or (row.get("telescope"), row.get("instrument")) != (telescope, instrument) for row in rows):
            raise ArchiveUnavailable("NOIRLab returned files from another night. Try again later.")
        return rows

    def header(self, md5, *, session=None):
        """every hdu header from archive index"""
        if not re.fullmatch(r"[a-f0-9]{32}", md5):
            raise ValueError("Invalid NOIRLab file.")
        with self.lock:
            if md5 in self.headers:
                self.headers.move_to_end(md5)
                return self.headers[md5]
        data = self._call("GET", f"{API}/header/{md5}/?format=json", session=session)
        if not isinstance(data, list) or not data or not all(isinstance(item, dict) for item in data):
            raise ArchiveUnavailable("NOIRLab returned an unreadable header. Try again later.")
        with self.lock:
            self.headers[md5] = data
            while len(self.headers) > 4096:
                self.headers.popitem(last=False)
        return data

    @contextmanager
    def header_reader(self):
        #reuse connections within one selection
        with self.session_factory() as session:
            read = partial(self.header, session=session)
            yield read, partial(self._calibration_headers, read)

    def _calibration_headers(self, read, md5s):
        with self.lock:
            missing = [md5 for md5 in md5s if md5 not in self.headers]
        found = {}
        #keep budgeted index requests sequential
        if self.on_request is None and len(missing) >= 2:
            found = self._parallel_headers(read, missing)
        return {md5: found[md5] if md5 in found else read(md5) for md5 in md5s}

    def _parallel_headers(self, read, missing):
        remaining = iter(missing[2:])
        lock, slots, failed = Lock(), 0, False

        def collect(reader):
            nonlocal slots, failed
            headers = {}
            try:
                while True:
                    with lock:
                        key = None if failed else next(remaining, None)
                    if key is None:
                        return headers
                    headers[key] = reader(key)
            except BaseException:
                with lock:
                    failed = True
                raise
            finally:
                #release idle connections before slow peers
                with lock:
                    slots -= 1
                    TRANSFERS.release()

        try:
            for _ in range(2):
                if not TRANSFERS.acquire(blocking=False):
                    return {}
                slots += 1
            with self.session_factory() as other, ThreadPoolExecutor(1, thread_name_prefix="noirlab-header") as pool:
                alternate = partial(self.header, session=other)
                #check first pair before requesting more
                pending = pool.submit(alternate, missing[1])
                found = {missing[0]: read(missing[0]), missing[1]: pending.result()}
                if len(missing) > 2:
                    pending = pool.submit(collect, alternate)
                    found.update(collect(read))
                    found.update(pending.result())
                return found
        finally:
            if slots:
                TRANSFERS.release(slots)


client = Client()


def valid_night(night):
    try:
        return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(night))) and 1990 <= date.fromisoformat(night).year <= 2100
    except ValueError:
        return False


def supported(row):
    return (text(row.get("telescope") or row.get("DTTELESC")), text(row.get("instrument") or row.get("DTINSTRU"))) in SUPPORTED


def coordinates(row):
    try:
        ra, dec = float(row["ra_center"]), float(row["dec_center"])
    except (KeyError, TypeError, ValueError):
        return None
    return (ra, dec) if math.isfinite(ra) and math.isfinite(dec) and 0 <= ra <= 360 and -90 <= dec <= 90 else None


def separation(a, b):
    ra1, dec1, ra2, dec2 = map(math.radians, (*a, *b))
    value = math.sin(dec1) * math.sin(dec2) + math.cos(dec1) * math.cos(dec2) * math.cos(ra1 - ra2)
    return math.degrees(math.acos(max(-1., min(1., value))))


def pointing_of(files):
    positions = [item["position"] for item in files if item["position"]]
    if not positions:
        return None
    ra, dec = zip(*positions)
    if max(ra) - min(ra) > 180:
        #keep pointings across zero together
        anchor = math.degrees(math.atan2(sum(math.sin(math.radians(v)) for v in ra),
                                         sum(math.cos(math.radians(v)) for v in ra)))
        ra = [anchor + (angle - anchor + 180) % 360 - 180 for angle in ra]
    return median(ra) % 360, median(dec)


def host_at(pointing):
    """catalog host nearest sequence pointing"""
    if pointing is None:
        return None
    from .archive_host_positions import positions
    from .lco_host_catalog import catalog
    hosts = catalog()[1]
    nearest = min(((separation(pointing, place), key) for key, place in positions().items() if key in hosts), default=None)
    return hosts[nearest[1]] if nearest is not None and nearest[0] <= HOST_RADIUS else None


def candidate_nights(rows, minimum=5):
    """nights near host with frame counts"""
    counts = Counter((row["telescope"], row["instrument"], row["caldat"]) for row in rows
                     if supported(row) and valid_night(str(row.get("caldat"))))
    return [{"telescope": t, "instrument": i, "night": n, "frames": c}
            for (t, i, n), c in sorted(counts.items(), key=lambda item: (item[0][2], item[0][0])) if c >= minimum]


def stamp(value):
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2}):(\d{2})(\.\d+)?Z?", text(value))
    if not match:
        raise ValueError("NOIRLab DATE-OBS needs verification.")
    day, hours, minutes, seconds, fraction = match.groups()
    result = datetime.fromisoformat(f"{day}T{hours}:{minutes}:{seconds}").replace(tzinfo=timezone.utc)
    return result.timestamp() + float(fraction or 0)


def iso(seconds):
    whole = math.floor(round(seconds, 3))
    milliseconds = round((round(seconds, 3) - whole) * 1000)
    return datetime.fromtimestamp(whole, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{milliseconds:03d}Z"


def started(row):
    """exposure start from date-obs"""
    value = text(row.get("DATE-OBS"))
    if value and "T" not in value and text(row.get("TIME-OBS")):
        value = f"{value}T{text(row['TIME-OBS'])}"
    #older tek files omit seconds padding
    value = re.sub(r"(?<=T\d\d:\d\d:)(\d)(?=\.\d+$)", r"0\1", value)
    try:
        return stamp(value)
    except ValueError:
        return stamp(row.get("dateobs_min", ""))


def frame(row, today=None):
    """normalise archive row or none"""
    profile = profile_for(row)
    role = ROLES.get(text(row.get("obs_type")).lower())
    if profile is None or role is None or text(row.get("proc_type")) != "raw" or text(row.get("prod_type") or "image") != "image":
        return None
    label = text(row.get("OBJECT"))
    if role == "flat" and "flat" not in label.lower() and text(row.get("obs_type")).lower() not in {"dflat", "dome flat"}:
        return None  #some galaxy frames filed as sky flats
    try:
        exposure = float(row["EXPTIME"] if row.get("EXPTIME") not in (None, "") else row["exposure"])
        observed = started(row)
        released = date.fromisoformat(str(row.get("release_date"))[:10])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(exposure) or exposure < 0 or (role == "bias") != (exposure == 0):
        return None
    try:
        seeing = float(row["seeing"])
        seeing = seeing if math.isfinite(seeing) and 0 < seeing < 20 else None
    except (KeyError, TypeError, ValueError):
        seeing = None
    code = band(row, role) if role in {"science", "flat"} else None
    return {"md5": row["md5sum"], "role": role, "object": label, "observed": observed, "exposure": exposure,
            "band": code, "label": filter_label(row), "layout": row_layout(row), "airmass": airmass(row),
            "seeing": seeing, "position": coordinates(row), "public": released <= (today or datetime.now(timezone.utc).date()),
            "released": released.isoformat(), "bytes": int(row.get("filesize") or 0), "proposal": text(row.get("proposal")),
            "night": str(row["caldat"]), "telescope": text(row["telescope"]), "instrument": text(row["instrument"])}


def entry(item):
    return {"id": item["md5"], "role": item["role"], "filename": filename(item["md5"]), "url": retrieve_url(item["md5"]),
            "observed_at": iso(item["observed"]), "exposure": item["exposure"],
            **({"filter_id": item["label"]} if item["band"] and item["label"] in CT09M_LEGACY_FILTERS else {}),
            "filter": BANDS[item["band"]] if item["band"] else item["label"], "bytes_expected": item["bytes"]}


def layout_pixels(layout):
    if layout:
        rows, columns = LAYOUTS[layout]["shape"]
        return rows * columns
    return 2028 * 2048  #soi layouts share mosaic dimensions


def calibration_for(run, rows=None, *, today=None, source=None):
    """up to seven calibration frames per kind"""
    rows = rows if rows is not None else (source or client).night_rows(run["query"]["telescope"], run["query"]["instrument"], run["night"])
    return _choose_calibration(run, _night_frames(rows, today))


def _night_frames(rows, today):
    return [item for row in rows if (item := frame(row, today)) is not None and item["public"]]


def _choose_calibration(run, frames):
    middle = (stamp(run["start"]) + stamp(run["end"])) / 2
    limit = max(0, min(CALIBRATION_LIMIT, STACK_PIXELS // layout_pixels(run.get("layout"))))
    #soi rows lack geometry so read headers
    science = set(run["science_md5"])
    same = [item for item in frames if item["role"] != "science" and item["layout"] in (run.get("layout"), "")
            and item["md5"] not in science]
    groups = {
        "bias": sorted((item for item in same if item["role"] == "bias"), key=lambda item: (abs(item["observed"] - middle), item["md5"])),
        "dark": sorted((item for item in same if item["role"] == "dark"), key=lambda item: (abs(item["observed"] - middle), item["md5"])),
    }
    flats = [item for item in same if item["role"] == "flat" and item["exposure"] > 0 and item["band"] == run["band"]]
    if run.get("archive_filter") in CT09M_LEGACY_FILTERS:
        flats = [item for item in flats if item["label"] == run["archive_filter"]]
    if run.get("layout") == "ct09m-dual":
        #open aperture dome flats can saturate
        wheel = run["archive_filter"].lower()
        if wheel.startswith("dia "):
            balanced = "cb " + wheel[4:]
            flats = [item for item in flats if item["label"].lower() in (wheel, balanced)]
            preferred = [item for item in flats if item["label"].lower() == balanced]
            if len(preferred) >= limit:
                flats = preferred
    sizes = Counter(round(item["exposure"], 2) for item in flats)
    groups["flat"] = sorted(flats, key=lambda item: (-sizes[round(item["exposure"], 2)], abs(item["observed"] - middle), item["md5"]))
    if run.get("layout") == "y4kcam-2x2" and len(flats) > limit:
        from .noirlab_flats import consistent_flats
        groups["flat"] = consistent_flats(run, groups["flat"], limit, middle)
    chosen = {role: sorted(items[:limit], key=lambda item: (item["observed"], item["md5"])) for role, items in groups.items()}
    if not chosen["bias"] or not chosen["flat"]:
        raise ValueError(MISSING_CALIBRATION)
    return chosen


def group_runs(rows, host=None, *, today=None, header=None):
    """group one night's rows into sequences"""
    frames = _night_frames(rows, today)
    return combine_exposures(_group_frames(frames, host, header=header), frames)


def _combined_id(parts):
    #bind each duration to its frames
    return run_id(f"{seconds:.2f}:{sequence}" for seconds, sequence in parts)


def _short_component(run):
    #keep valid frames from interleaved exposures
    return run.get("import_error") == TOO_FEW and run.get("frames", 0) + run.get("off_field", 0) >= MINIMUM_FRAMES


def combine_exposures(runs, frames=None, *, pending=False):
    """Join adjacent or interleaved sequences of the same field."""
    groups, result = {}, []
    for run in runs:
        if ((run.get("import_error") and not _short_component(run)) or run.get("exposures") or run.get("layout") is None
                or (not pending and (not run.get("screened") or not run.get("layout")))
                or not run.get("host") or not run.get("band")
                or not run.get("dataset_scope", "").split(":")[0]):
            result.append(run)
            continue
        key = tuple(run.get(k) for k in ("target", "host", "night", "telescope", "site", "camera",
                                         "layout", "dataset_scope", "band", "archive_filter"))
        groups.setdefault(key, []).append(run)
    for parts in groups.values():
        parts.sort(key=lambda r: (r["start"], r["id"]))
        if len(parts) == 1:
            result.extend(parts)
            continue
        joined = _join_exposures(parts, frames)
        result.extend([joined] if joined else parts)
    return sorted(result, key=lambda r: (r["start"], r["camera"], r["filter"]), reverse=True)


def _join_exposures(parts, frames):
    durations = sorted({r["exposure"] for r in parts})
    count = sum(r["frames"] for r in parts)
    if len(durations) != len(parts) or count < MINIMUM_FRAMES or count + 3 * CALIBRATION_LIMIT > MAX_FRAMES:
        return None
    #keep separate visits apart
    last = parts[0]
    for part in parts[1:]:
        if stamp(part["start"]) - stamp(last["end"]) - last["exposure"] > 600:
            return None
        if part["end"] > last["end"]:
            last = part
    run = {**parts[0], "id": _combined_id((r["exposure"], r["id"]) for r in parts),
           "exposures": durations, "exposure": durations[0], "frames": count, "end": last["end"]}
    if off_field := sum(r.get("off_field", 0) for r in parts):
        run.update(off_field=off_field, import_error=None)
    run["span_minutes"] = round((stamp(last["end"]) + last["exposure"] - stamp(run["start"])) / 60, 1)
    for key, reduce in (("airmass_min", min), ("airmass_max", max), ("seeing", median)):
        values = [r[key] for r in parts if r.get(key) is not None]
        if values:
            run[key] = reduce(values)
    if frames is None:
        return run
    #validate indexed groups against full metadata
    files = sorted((item for r in parts for item in r["files"]), key=lambda f: f["observed_at"])
    if len({f["id"] for f in files}) != count or any(
            stamp(b["observed_at"]) < stamp(a["observed_at"]) + a["exposure"] - .001
            for a, b in zip(files, files[1:])):
        return None
    by_id = {item["md5"]: item for item in frames}
    centers = [pointing_of([by_id[key] for key in r["science_md5"]]) for r in parts]
    if any(c is None for c in centers) or any(separation(centers[0], c) > HOST_RADIUS for c in centers[1:]):
        return None
    run.update(files=files, science_md5=[f["id"] for f in files], science_files=[f["filename"] for f in files])
    chosen = _choose_calibration(run, frames)
    run["calibration"] = {role: len(items) for role, items in chosen.items()}
    return run


def _group_frames(frames, host=None, *, header=None, selected=None):
    from .lco_host_catalog import archive_host, archive_target, catalog
    groups = {}
    for item in frames:
        if item["role"] == "science":
            key = (item["telescope"], item["instrument"], item["night"], item["object"], round(item["exposure"], 2),
                   item["band"], item["label"], item["layout"], item["proposal"])
            groups.setdefault(key, []).append(item)
    runs = []
    for (telescope, instrument, night, label, exposure, code, archive_filter, layout, proposal), files in groups.items():
        original_count = len(files)
        mixed_fields = False
        if instrument == "soi" and original_count >= MINIMUM_FRAMES:
            #labels can persist after telescope slews
            center = pointing_of(files)
            if center is not None:
                far = {f["md5"] for f in files if f["position"] and separation(f["position"], center) > 2 * HOST_RADIUS}
                mixed_fields = len(far) * 2 >= sum(f["position"] is not None for f in files)
                if far and not mixed_fields:
                    files = [f for f in files if f["md5"] not in far]
        sequence = run_id(item["md5"] for item in files)
        if selected is not None and sequence != selected:
            continue
        if not _covers_sequence(layout, sequence):
            layout = None
        files.sort(key=lambda item: (item["observed"], item["md5"]))
        pointing = pointing_of(files)
        if host is not None and (pointing is None or separation(pointing, (host["ra"], host["dec"])) > HOST_RADIUS):
            continue
        screened = True
        if header is not None and original_count >= MINIMUM_FRAMES and (layout == "" or (code is None and not archive_filter)):
            try:
                headers = header(files[0]["md5"])
                merged = {**headers[0], **(headers[1] if len(headers) > 1 else {})}
                layout = layout_for(headers) if layout == "" else layout
                code, archive_filter = (band(merged), filter_label(merged)) if code is None and not archive_filter else (code, archive_filter)
            except ValueError:  #unreadable header lists sequence without verdict
                screened = False
        elif layout == "":
            screened = False
        profile = PROFILES[(telescope, instrument)]
        if host is not None:
            identity = {"host": host["name"], "host_status": host["status"]}
            status = archive_target(label).get("status") if archive_host(label) == host.get("key") else None
            status = status or archive_target(host["name"]).get("status")
        else:
            key = archive_host(label)
            entry_host = catalog()[1].get(key) if key else host_at(pointing)
            identity = {"host": entry_host["name"], "host_status": entry_host["status"]} if entry_host else {}
            status = archive_target(label).get("status") if key else archive_target(entry_host["name"]).get("status") if entry_host else None
        error = ("This NOIRLab sequence has no usable target name." if not 1 <= len(label) <= 120
                 else "This NOIRLab sequence is labelled as a calibration, not a target." if CALIBRATION_LABEL.search(label)
                 else "This NOIRLab sequence covers multiple fields with no clear target." if mixed_fields
                 else GEOMETRY_ERROR if layout is None else FILTER_ERROR if code is None
                 else TOO_FEW if len(files) < MINIMUM_FRAMES
                 else "Too many frames. Use the source archive for this night." if len(files) > MAX_FRAMES else None)
        start, end = files[0]["observed"], files[-1]["observed"]
        masses = [item["airmass"] for item in files if item["airmass"] is not None]
        seeing = [item["seeing"] for item in files if item["seeing"] is not None]
        run = {"id": sequence, "provider": "noirlab", "target": label, **identity,
               **({"status": status} if status else {}), "night": night, "telescope": profile["telescope"],
               "site": profile["site"], "camera": profile["camera"], "filter": BANDS[code] if code else archive_filter,
               "archive_filter": archive_filter, "band": code, "exposure": exposure, "dataset_scope": f"{proposal}:{instrument}",
               "frames": len(files), "darks": 0, "calibrated": False, "start": iso(start), "end": iso(end),
               "span_minutes": round((end - start + exposure) / 60, 1),
               **({"airmass_min": round(min(masses), 3), "airmass_max": round(max(masses), 3)} if masses else {}),
               **({"seeing": round(median(seeing), 2)} if seeing else {}),
               "layout": layout, "screened": screened, "science_md5": [item["md5"] for item in files],
               "science_files": [filename(item["md5"]) for item in files], "files": [entry(item) for item in files],
               "import_error": error, "query": {"target": label, "night": night, "telescope": telescope, "instrument": instrument}}
        if original_count != len(files):
            run["off_field"] = original_count - len(files)
        if (not error or _short_component(run)) and layout is not None and selected is None:
            try:
                chosen = _choose_calibration(run, frames)
                run["calibration"] = {role: len(items) for role, items in chosen.items()}
            except ValueError as problem:
                run["import_error"] = str(problem)
        runs.append(run)
    return sorted(runs, key=lambda r: (r["start"], r["camera"], r["filter"]), reverse=True)


def query(target, night, telescope, instrument):
    target = text(target)
    if not 1 <= len(target) <= 120 or any(ord(char) < 32 for char in target):
        raise ValueError("Choose a NOIRLab sequence from the results.")
    if (telescope, instrument) not in SUPPORTED or not valid_night(night):
        raise ValueError("Choose a NOIRLab sequence from the results.")
    return {"target": target, "night": night, "telescope": telescope, "instrument": instrument}


def select(run_id_value, search, *, source=None, today=None):
    """relist night and attach calibration by role"""
    source = source or client
    if not re.fullmatch(r"[a-f0-9]{64}", str(run_id_value)):
        raise ValueError("Choose a NOIRLab sequence from the results.")
    search = query(**search)
    if isinstance(source, Client):
        source = source.for_selection()
    rows = source.night_rows(search["telescope"], search["instrument"], search["night"])
    with source.header_reader() as (header, calibration_headers):
        return _select_frames(_night_frames(rows, today), run_id_value, search, header, calibration_headers)


def _select_frames(frames, run_id_value, search, header, calibration_headers):
    run = next(iter(_group_frames(frames, header=header, selected=run_id_value)), None)
    if run is None:
        #old queued ids keep original selections
        relevant = [f for f in frames if f["role"] != "science" or f["object"] == search["target"]]
        #check membership before requesting detector headers
        possible = combine_exposures(_group_frames(relevant), pending=True)
        if any(r["id"] == run_id_value and r.get("exposures") for r in possible):
            runs = combine_exposures(_group_frames(relevant, header=header), relevant)
            run = next((r for r in runs if r["id"] == run_id_value), None)
    if run is None or run["target"] != search["target"]:
        raise ValueError("This NOIRLab sequence changed. Search again.")
    if run["layout"] is None:
        raise ValueError(GEOMETRY_ERROR)
    if not run["screened"]:
        raise ArchiveUnavailable("NOIRLab could not describe this sequence. Try again later.")
    if run["import_error"]:
        raise ValueError(run["import_error"])
    chosen = _choose_calibration(run, frames)
    if search["instrument"] == "soi":
        #soi geometry needs each chosen header
        headers = calibration_headers([item["md5"] for items in chosen.values() for item in items])
        for role in chosen:
            chosen[role] = [item for item in chosen[role] if layout_for(headers[item["md5"]]) == run["layout"]]
        if not chosen["bias"] or not chosen["flat"]:
            raise ValueError(MISSING_CALIBRATION)
    calibration = [entry(item) for role in ("bias", "dark", "flat") for item in chosen[role]]
    files = run["files"] + calibration
    if len(files) > MAX_FRAMES:
        raise ValueError("Too many frames. Use the source archive for this night.")
    return {**{k: v for k, v in run.items() if k not in {"science_md5"}}, "files": files, "darks": len(chosen["dark"]),
            "calibration": {role: len(items) for role, items in chosen.items()}, "acknowledgement": ACKNOWLEDGEMENT,
            "rice_tile_rows": RICE_TILE_ROWS, "source_url": SOURCE + "/portal/search/"}


def label_key(value):
    return re.sub(r"[^a-z0-9]", "", text(value).lower())


def listing_run(run):
    """sequence for results without frame list"""
    return {key: value for key, value in run.items() if key not in {"files", "science_md5"}}


class Archive:
    """live searches by planet or host"""

    def __init__(self, source=None):
        self.source = source

    def listing(self, target, night, *, fresh=False, selected="", today=None):
        from .archive_host_positions import position
        from .lco_host_catalog import archive_host, catalog
        source = self.source or client
        target = text(target)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+'()\-]{1,79}", target):
            raise ValueError("Enter a planet or host star.")
        if not valid_night(night):
            raise ValueError("Choose a valid observing night.")
        if selected and not re.fullmatch(r"[a-f0-9]{64}", selected):
            raise ValueError("Choose a NOIRLab sequence from the results.")
        key = archive_host(target)
        host = catalog()[1].get(key) if key else None
        located = position(key) if host else None
        runs = []
        if located:
            #one cone search finds pointed imagers
            described = {"key": key, "name": host["name"], "status": host["status"], "ra": located[0], "dec": located[1]}
            found, _ = source.position_search(located[0], located[1], .05, night)
            for item in candidate_nights(found, minimum=1):
                rows = source.night_rows(item["telescope"], item["instrument"], night)
                runs += group_runs(rows, described, today=today, header=source.header)
        else:
            #match archive target label without position
            for telescope, instrument in sorted(SUPPORTED):
                rows = source.night_rows(telescope, instrument, night)
                runs += [run for run in group_runs(rows, today=today, header=source.header)
                         if label_key(run["target"]) == label_key(target) or (key and archive_host(run["target"]) == key)]
        runs.sort(key=lambda r: (r["start"], r["camera"], r["filter"]), reverse=True)
        return {"runs": [listing_run(run) for run in runs], "truncated": False, "query": {"target": target, "night": night},
                "source_url": SOURCE + "/portal/search/", "fetched_at": datetime.now(timezone.utc).isoformat()}

    def select(self, run_id_value, search, *, today=None):
        return select(run_id_value, search, source=self.source or client, today=today)


archive = Archive()



STRUCTURAL = re.compile(r"(SIMPLE|BITPIX|NAXIS\d*|EXTEND|BZERO|BSCALE|BLANK|PCOUNT|GCOUNT|XTENSION|CHECKSUM|DATASUM|"
                        r"EXTNAME|EXTVER|IMAGEID|INHERIT|NEXTEND|Z\w*|TFIELDS|TTYPE\d+|TFORM\d+|THEAP)")
WCS = re.compile(r"(CTYPE\d|CRVAL\d|CRPIX\d|CDELT\d|CROTA\d|CD\d_\d|PC\d_\d|PV\d_\d+|WCSDIM|WCSASTRM|WAT\d_\d+|"
                 r"LTV\d|LTM\d_\d|ATV\d|ATM\d_\d|DTV\d|DTM\d_\d|CUNIT\d|LONPOLE|LATPOLE|WCSNAME)")
SECTIONS = re.compile(r"(DATASEC|TRIMSEC|BIASSEC|DETSEC|CCDSEC|AMPSEC|ORIGSEC|DETSIZE|CCDSIZE|ROISEC\d+|[ABCDT]SEC\d\d)")
SITE_KEYS = {"LATITUDE", "LATITIDE", "LONGITUD", "LONGITUDE", "ALTITUDE", "HEIGHT", "ELEVATION", "OBS-LAT",
             "OBS-LONG", "OBS-ELEV", "SITELAT", "SITELONG", "SITEELEV"}


def verify_checksums(data):
    """open file and check fits checksums"""
    from .noirlab_checksums import verify_tables
    if len(data) > MAX_FILE:
        raise ValueError("NOIRLab image exceeds the supported size.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            verify_tables(data, DamagedImage)
    except DamagedImage:
        raise
    except (OSError, ValueError, TypeError, IndexError, KeyError) as error:
        raise DamagedImage("NOIRLab returned an unreadable FITS image. Retry the import.") from error


def _section(index, box):
    y0, y1, x0, x1 = box
    return f"HDU {index} [{x0 + 1}:{x1},{y0 + 1}:{y1}]"


def transform_note(layout):
    return (f"{layout}: {LAYOUTS[layout]['note']} Original integer pixels in one image, lossless RICE_1 tile compression; "
            "header merged from the primary and image extensions; non-standard WCS removed.")


def _merged_header(headers, layout, frame_entry, role, code, source_sha, host=None):
    output = fits.Header()
    used = [headers[index] for index in sorted({piece[0] for piece in LAYOUTS[layout]["pieces"]})]
    for number, header in enumerate([headers[0], used[0]]):
        for card in header.cards:
            key = card.keyword
            if (not key or key == "COMMENT" or STRUCTURAL.fullmatch(key) or WCS.fullmatch(key)
                    or SECTIONS.fullmatch(key) or key in SITE_KEYS
                    or ("sections" in LAYOUTS[layout] and re.fullmatch(r"A[BD]SEC\d\d", key))):
                continue
            if key == "HISTORY":
                output.add_history(str(card.value))
                continue
            if number and any(other.get(key) != card.value for other in used[1:]):
                continue  #skip amplifier specific values
            try:
                output[key] = (card.value, card.comment)
            except (ValueError, TypeError):
                continue  #skip malformed original cards
    profile = profile_for(output)
    site = SITES[profile["site"]]
    for key in ("GAIN", "RDNOISE", "SATURATE", "EQUINOX", "EPOCH"):
        try:
            float(output[key])
        except KeyError:
            pass
        except (TypeError, ValueError):
            del output[key]  #soi writes unknown here
    if "FILTER" in output and not isinstance(output["FILTER"], str):
        output["FILTPOS"] = (output["FILTER"], "Original FILTER: filter wheel position")
        del output["FILTER"]
    if code:
        output["FILTER"] = (BANDS[code], "Verified passband (EXOTIC name)")
        output["NLBAND"] = (code, "AAVSO filter code")
    value = airmass(output)
    output.remove("AIRMASS", ignore_missing=True)
    if value is not None:
        output["AIRMASS"] = (value, "From original AIRMASS or SECZ at exposure start")
    if "TIMESYS" in output and text(output["TIMESYS"]) != "UTC":
        output["OTIMESYS"] = (output["TIMESYS"], "Original TIMESYS")
    output["TIMESYS"] = ("UTC", "DATE-OBS is UTC exposure start")
    start = started(dict(output))
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?", text(output.get("DATE-OBS"))):
        output["DATE-OBS"] = (iso(start)[:-1], "UTC exposure start, from DATE-OBS and TIME-OBS")
    for key in ("MJD-OBS", "MJDHDR"):
        try:
            if abs((float(output[key]) - 40587) * 86400 - start) > 1:
                del output[key]  #soi records integer mjd
        except KeyError:
            pass
        except (TypeError, ValueError):
            del output[key]
    output["SITELAT"] = (site["latitude"], "Verified site latitude (deg N)")
    output["SITELONG"] = (site["longitude"], "Verified site longitude (deg E)")
    output["SITEELEV"] = (site["elevation"], "Verified site elevation (m)")
    binning = int(LAYOUTS[layout]["ccdsum"].split()[0])
    output["PIXSCALE"] = (round(profile["pixel_scale"] * binning, 4), "Documented arcsec/pixel at this binning")
    if role == "science" and isinstance(host, str) and re.fullmatch(r"[ -~]{1,60}", host.strip()):
        output["NLHOST"] = (host.strip(), "Catalogue host at this pointing")
    output["NLLAYOUT"] = (layout, "Verified NOIRLab readout layout")
    output["NLROLE"] = (role, "Role in the imported sequence")
    output["NLMD5"] = (frame_entry["id"], "NOIRLab archive md5sum")
    output["NLSRCSHA"] = (source_sha, "SHA-256 of the downloaded file")
    for index, box, destination, _ in LAYOUTS[layout]["pieces"]:
        original = {key: text(headers[index].get(key)) for key in ("DATASEC", "BIASSEC", "TRIMSEC", "DETSEC") if headers[index].get(key)}
        output.add_history(f"{_section(index, box)} -> image [{destination[1] + 1}:{destination[1] + box[3] - box[2]},"
                           f"{destination[0] + 1}:{destination[0] + box[1] - box[0]}]"
                           + (" original " + " ".join(f"{k}={v}" for k, v in original.items()) if original else ""))
    output.add_history(f"Exoplanet World: NOIRLab {frame_entry['id']} {transform_note(layout)}"[:4000])
    return output


def _expected_code(frame_entry):
    names = {name: code for code, name in BANDS.items()}
    return names.get(frame_entry.get("filter"))


def transcode(data, frame_entry, *, target=None, layout=None, host=None):
    """transcode downloaded file to stored fits"""
    verify_checksums(data)
    stored, header, _ = _transcode_verified(data, frame_entry, target, layout, host, inspect=False)
    return stored, header


def _transcode_verified(data, frame_entry, target, layout, host, *, inspect, tile_rows=RICE_TILE_ROWS):
    role = frame_entry["role"]
    if role not in FOLDERS:
        raise ValueError("Unexpected NOIRLab calibration role.")
    source_sha = hashlib.sha256(data).hexdigest()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with fits.open(io.BytesIO(data), memmap=False) as hdus:
            headers = [hdu.header.copy() for hdu in hdus]
            key = layout_for(headers)
            if key is None:
                raise ValueError(GEOMETRY_ERROR)
            if layout and key != layout:
                raise ValueError("NOIRLab sequence mixes detector configurations. No frames were skipped.")
            merged = {**headers[0], **headers[1]}
            try:
                exposure = float(merged["EXPTIME"])
                observed = started(merged)
            except (KeyError, TypeError, ValueError):
                raise ValueError("A NOIRLab image is missing its exposure time or start.") from None
            code = band(merged, role) if role in {"science", "flat"} else None
            expected_code = _expected_code(frame_entry)
            if (abs(observed - stamp(frame_entry["observed_at"])) >= 1 or abs(exposure - frame_entry["exposure"]) > .011
                    or (role == "science" and target is not None and text(merged.get("OBJECT")) != text(target))
                    or (role in {"science", "flat"} and (code is None or code != expected_code))
                    or ("filter_id" in frame_entry and frame_entry["filter_id"] != filter_label(merged))
                    or (role == "bias") != (exposure == 0)):
                raise ValueError("A NOIRLab image does not match the selected sequence.")
            if role == "flat" and "dome_setup" in frame_entry:
                from .noirlab_flats import validate_dome
                validate_dome(headers, frame_entry)
            spec = LAYOUTS[key]
            pieces = []
            for index, (y0, y1, x0, x1), _, _ in spec["pieces"]:
                try:
                    pixels = hdus[index].data
                except Exception as error:
                    #bad bytes not bad selection
                    raise DamagedImage("NOIRLab returned a damaged image. Retry the import.") from error
                if pixels is None or pixels.shape != (headers[index]["NAXIS2"], headers[index]["NAXIS1"]):
                    raise ValueError(GEOMETRY_ERROR)
                if pixels.dtype.kind not in "ui":
                    raise ValueError("NOIRLab raw frames must hold integer pixels.")
                pieces.append(np.asarray(pixels))
            dtype = np.result_type(*(piece.dtype for piece in pieces))
            image = np.empty(spec["shape"], dtype=dtype)
            for pixels, (_, (y0, y1, x0, x1), (dy, dx), overscan) in zip(pieces, spec["pieces"]):
                image[dy:dy + y1 - y0, dx:dx + x1 - x0] = pixels[y0:y1, x0:x1]
                if role in {"bias", "flat"}:
                    level = float(np.median(pixels[y0:y1:4, x0:x1:4]))
                    bias = float(np.median(pixels[overscan[0]:overscan[1], overscan[2]:overscan[3]]))
                    if role == "bias" and abs(level - bias) > 300:
                        raise UnusableFrame("A NOIRLab bias frame records light. Choose another night.")
                    if role == "flat" and (level - bias < 1000 or level > 50000):
                        raise UnusableFrame(FLAT_EXPOSURE)
            header = _merged_header(headers, key, frame_entry, role, code, source_sha, host)
    stored = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  #long comments get shortened to fit
        #preserve older archive checksums on restore
        tile_shape = (tile_rows, image.shape[1]) if tile_rows else None
        compressed = fits.CompImageHDU(data=image, header=header, compression_type="RICE_1", tile_shape=tile_shape)
        fits.HDUList([fits.PrimaryHDU(), compressed]).writeto(
            stored, output_verify="silentfix")
    stored = stored.getvalue()
    with fits.open(io.BytesIO(stored), memmap=False) as check:
        if check[1].data.dtype != image.dtype or not np.array_equal(check[1].data, image):
            raise ValueError("Lossless compression check failed for a NOIRLab frame.")
        written = check[1].header.copy()
        warning = None
        if inspect and role == "science":
            from .frame_checks import image_warning
            warning = image_warning(check[1])
    return stored, written, warning


def _inspect_saved(stored, item, layout, receipt):
    """Inspect a verified frame reused on retry."""
    from .archive_downloads import UNCHECKED, retry_warning
    from .frame_checks import image_warning
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with fits.open(io.BytesIO(stored), memmap=False) as hdus:
            if len(hdus) != 2 or not isinstance(hdus[1], fits.CompImageHDU):
                raise ValueError("Saved NOIRLab frame is unreadable. Start a new import.")
            header = hdus[1].header.copy()
            if (text(header.get("NLMD5")) != item["id"] or text(header.get("NLROLE")) != item["role"]
                    or text(header.get("NLLAYOUT")) != layout or not re.fullmatch(r"[a-f0-9]{64}", text(header.get("NLSRCSHA")))):
                raise ValueError("Saved NOIRLab frames differ from the selected sequence. Start a new import.")
            if item["role"] != "science":
                return header, None
            warning = retry_warning(receipt)
            return header, image_warning(hdus[1]) if warning is UNCHECKED else warning



#some archive files damaged in noirlab copy
DAMAGED_FRACTION = .1
DAMAGED = "NOIRLab's copy of more than one in ten frames in this sequence is damaged. Choose another night."
CALIBRATION_DAMAGED = "NOIRLab's copy of a calibration frame for this night is damaged. Choose another night."


def damaged_limit(science_frames):
    return int(science_frames * DAMAGED_FRACTION)


def check_manifest(manifest):
    files, damaged = manifest.get("files"), manifest.get("damaged", [])
    if "rice_tile_rows" in manifest and (type(manifest["rice_tile_rows"]) is not int or manifest["rice_tile_rows"] != RICE_TILE_ROWS):
        raise ValueError("Unsupported NOIRLab compression layout.")
    if (not isinstance(files, list) or not files or len(files) > MAX_FRAMES or not isinstance(damaged, list)
            or any(not isinstance(item, dict) or item.get("role") != "science"
                   or not re.fullmatch(r"[a-f0-9]{32}", str(item.get("id"))) for item in damaged)):
        raise ValueError("The NOIRLab frame list does not match the selected sequence.")
    science = [item["id"] for item in files if item.get("role") == "science"]
    #damaged frames still belong to sequence
    selection = run_id(science + [item["id"] for item in damaged])
    if "exposures" in manifest:
        parts = {}
        for item in files + damaged:
            if item["role"] == "science":
                seconds = item.get("exposure")
                if type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds <= 0:
                    raise ValueError("Invalid NOIRLab exposure time.")
                parts.setdefault(round(seconds, 2), []).append(item["id"])
        if len(parts) < 2 or sorted(parts) != manifest["exposures"]:
            raise ValueError("Invalid NOIRLab exposure sequence.")
        selection = _combined_id((seconds, run_id(ids)) for seconds, ids in parts.items())
    if (manifest.get("provider") != "noirlab" or selection != manifest.get("id")
            or len(science) < MINIMUM_FRAMES or len(damaged) > damaged_limit(len(science) + len(damaged))):
        raise ValueError("The NOIRLab frame list does not match the selected sequence.")
    if not {"bias", "flat"} <= {item.get("role") for item in files}:
        raise ValueError(MISSING_CALIBRATION)
    if len({item["id"] for item in files}) != len(files) or manifest.get("layout") not in LAYOUTS:
        raise ValueError("The NOIRLab frame list does not match the selected sequence.")
    if not _covers_sequence(manifest["layout"], selection):
        raise ValueError(GEOMETRY_ERROR)
    for item in files:
        if (item.get("role") not in FOLDERS or not re.fullmatch(r"[a-f0-9]{32}", str(item.get("id")))
                or item.get("filename") != filename(item["id"]) or not NAME.fullmatch(item["filename"])
                or item.get("url") != retrieve_url(item["id"])):
            raise ValueError("A NOIRLab download link does not match the selected frame.")
        stamp(item["observed_at"])
    if "flat_replacement" in manifest:
        from .noirlab_flats import validate_selection
        validate_selection(manifest)
    return files


@contextmanager
def _slot(limit, stopped):
    while not limit.acquire(timeout=.2):
        check_cancelled(stopped)
    try:
        check_cancelled(stopped)
        yield
    finally:
        limit.release()


def import_archive(root: Path, progress, cancelled):
    if not (root / MANIFEST).is_file() or (root / "dataset" / PROVENANCE).is_file():
        return
    check_cancelled(cancelled)
    from .archive_downloads import completed_downloads, remember_retry_warnings
    from .noirlab_transfers import FrameQueue, public_request, shareable, transfers
    provenance, files, damaged, unusable = [], [], [], []
    checks, remaining_cards = {}, 100_000
    try:
        manifest = json.loads((root / MANIFEST).read_text())
        files = check_manifest(manifest)
        if "flat_replacement" in manifest:
            from .noirlab_flats import activate
            activate(root, manifest, cancelled)
        from .lco_downloads import DownloadCache
        from .lco_resources import check_import_space
        cache = DownloadCache(root, manifest, provider="noirlab")
        #check calibration after first transfer batch
        pending = files[:TRANSFER_LIMIT] + sorted(files[TRANSFER_LIMIT:], key=lambda item: item["role"] == "science")
        counts = Counter(item["role"] for item in files)
        rejected = Counter()
        total, signature, progress_lock = 0, None, Lock()
        shared_sizes = []
        target, layout, host = manifest.get("target"), manifest["layout"], manifest.get("host")

        def report(action):
            with progress_lock:
                progress(3 + 12 * len(provenance) // len(files), f"{action} NOIRLab FITS {len(provenance)} of {len(files)}")

        def download(item, session, stopped, *, recheck=False):
            attempt = 0
            size = item.get("bytes_expected")
            #bound silence between reads only
            initial_timeout = 60
            if not recheck and type(size) is int and 0 < size <= 24 * 1024**2:
                initial_timeout = 12 if size <= 2 * 1024**2 else 30
            while True:
                try:
                    read_timeout = 60 if attempt else initial_timeout
                    with _slot(TRANSFERS, stopped), session.get(
                            item["url"], stream=True, timeout=(10, read_timeout), allow_redirects=False) as response:
                        if response.status_code == 403:
                            raise ValueError(NOT_PUBLIC)
                        if response.status_code in (404, 410):
                            raise ValueError("NOIRLab no longer serves this file. Search again.")
                        data = read_response(response, MAX_FILE, stopped)
                    if item.get("bytes_expected") and len(data) != item["bytes_expected"]:
                        #md5sum predates header updates so check size
                        raise DamagedImage("NOIRLab returned an incomplete image. Retry the import.")
                    verify_checksums(data)
                    return data, shareable(response, item["url"], session=session)
                except (requests.RequestException, ArchiveUnavailable, DamagedImage) as error:
                    status = getattr(getattr(error, "response", None), "status_code", None)
                    if status is not None and 400 <= status < 500 and status not in (408, 429):
                        raise ValueError("NOIRLab refused the next FITS frame.") from error
                    if attempt == DOWNLOAD_ATTEMPTS - 1:
                        if isinstance(error, DamagedImage):
                            raise
                        raise ArchiveUnavailable("NOIRLab could not deliver the next FITS frame.") from error
                report("Retrying")
                if stopped.wait(DOWNLOAD_WAITS[attempt]):
                    check_cancelled(stopped)
                attempt += 1

        def convert(data, item, stopped):
            try:
                with _slot(CONVERSIONS, stopped):
                    stored, header, warning = _transcode_verified(data, item, target, layout, host, inspect=True,
                                                                tile_rows=manifest.get("rice_tile_rows"))
            except UnusableFrame as error:
                #skip one bad calibration frame
                return None, str(error), hashlib.sha256(data).hexdigest(), None, None
            return stored, header, header["NLSRCSHA"], None, warning

        def fetch(index, session, stopped):
            check_cancelled(stopped)
            item = pending[index]
            shared = transfers.take(root.name, manifest["id"], item)
            saved = cache.read_verified(item, MAX_FILE)
            if saved:
                stored, digest = saved
                with _slot(CONVERSIONS, stopped):
                    receipt = cache.verified[FOLDERS[item["role"]] + "/" + item["filename"]]
                    header, warning = _inspect_saved(stored, item, layout, receipt)
                return stored, header, text(header["NLSRCSHA"]), digest, warning
            if shared is not None and public_request(session, item["url"]):
                try:
                    verify_checksums(shared)
                    result = convert(shared, item, stopped)
                except ValueError:
                    pass  #recheck against the original archive
                else:
                    if result[0] is not None:
                        with progress_lock:
                            shared_sizes.append(len(shared))
                        return result
            del shared
            data, can_share = download(item, session, stopped)
            try:
                result = convert(data, item, stopped)
                if can_share and result[0] is not None:
                    transfers.offer(root.name, manifest["id"], item, data)
                return result
            except DamagedImage:
                again, _ = download(item, session, stopped, recheck=True)
                if hashlib.sha256(again).digest() != hashlib.sha256(data).digest():
                    #transfer fault so archive copy fine
                    return convert(again, item, stopped)
                reason = None if item["role"] == "science" else CALIBRATION_DAMAGED
                return None, reason, hashlib.sha256(data).hexdigest(), None, None

        retry_flats = None
        report("Downloading")
        with completed_downloads(len(files), fetch, requests.Session, cancelled, FrameQueue(pending), pipeline=True) as downloads:
            for index, (stored, header, source_sha, saved_digest, warning) in downloads:
                check_cancelled(cancelled)
                item = pending[index]
                if "flat_sha256" in item and (stored is None or item["flat_source_sha256"] != source_sha):
                    raise ValueError("The verified NOIRLab flat changed. Reimport the sequence.")
                if stored is None and item["role"] != "science":
                    #stop once half becomes impossible
                    rejected[item["role"]] += 1
                    unusable.append({**{k: v for k, v in item.items() if k != "url"}, "source_sha256": source_sha, "reason": header})
                    if rejected[item["role"]] * 2 > counts[item["role"]]:
                        if item["role"] == "flat" and header == FLAT_EXPOSURE and "flat_replacement" not in manifest:
                            retry_flats = [record for record in unusable if record["role"] == "flat"]
                            break
                        raise ValueError(header)
                    cache.names.discard(f"{FOLDERS[item['role']]}/{item['filename']}")
                    report("Downloading")
                    continue
                if stored is None:
                    damaged.append({**{k: v for k, v in item.items() if k != "url"}, "source_sha256": source_sha})
                    if len(damaged) > damaged_limit(counts["science"]):
                        raise ValueError(DAMAGED)
                    cache.names.discard(f"{FOLDERS[item['role']]}/{item['filename']}")
                    report("Downloading")
                    continue
                current = (text(header.get("NLLAYOUT")), header.get("NAXIS1"), header.get("NAXIS2"), text(header.get("CCDSUM")))
                if signature and current != signature:
                    raise ValueError("NOIRLab sequence mixes detector configurations. No frames were skipped.")
                signature = current
                digest = saved_digest or hashlib.sha256(stored).hexdigest()
                if "flat_sha256" in item and item["flat_sha256"] != digest:
                    raise ValueError("The verified NOIRLab flat changed. Reimport the sequence.")
                total += len(stored)
                check_import_space(root, len(files), header["NAXIS1"], header["NAXIS2"], downloaded=len(provenance) + 1,
                                   total_bytes=total, written_bytes=cache.written_bytes)
                if saved_digest is None:
                    cache.write(item, stored, digest)
                if item["role"] == "science":
                    key = cache.verified["science/" + item["filename"]][0]
                    #bound retained headers across long nights
                    keep = len(header) <= remaining_cards
                    checks[key] = (header if keep else None, warning)
                    if keep:
                        remaining_cards -= len(header)
                provenance.append({**{k: v for k, v in item.items() if k != "url"},
                                   **({"warning": warning} if item["role"] == "science" else {}),
                                   "path": f"{FOLDERS[item['role']]}/{item['filename']}", "bytes": len(stored),
                                   "sha256": digest, "source_sha256": source_sha, "transform": transform_note(layout)})
                report("Checking saved" if saved_digest else "Downloading")
        check_cancelled(cancelled)
        if retry_flats:
            from .noirlab_flats import alternatives, illumination, pin, staging
            with _slot(TRANSFERS, cancelled):
                pending = alternatives(root, manifest, retry_flats, client, cancelled)
            if not pending:
                raise ValueError(FLAT_EXPOSURE)
            check_cancelled(cancelled)
            remember_retry_warnings(cache.verified, checks)
            original = cache
            cache = staging(root, manifest, pending)
            replacements, lighting = {}, None
            report("Retrying")
            with completed_downloads(len(pending), fetch, requests.Session, cancelled, FrameQueue(pending), pipeline=True) as downloads:
                for index, (stored, header, source_sha, saved_digest, _) in downloads:
                    check_cancelled(cancelled)
                    if stored is None:
                        raise ValueError(header)
                    if lighting is None:
                        lighting = illumination(header)
                    elif illumination(header) != lighting:
                        raise ValueError(FLAT_EXPOSURE)
                    item = pending[index]
                    total += len(stored)
                    check_import_space(root, len(files) + len(pending), header["NAXIS1"], header["NAXIS2"],
                                       downloaded=len(provenance) + len(replacements) + 1, total_bytes=total,
                                       written_bytes=original.written_bytes + cache.written_bytes)
                    digest = saved_digest or hashlib.sha256(stored).hexdigest()
                    if saved_digest is None:
                        cache.write(item, stored, digest)
                    replacements[index] = {**item, "flat_source_sha256": source_sha, "flat_sha256": digest}
                    del stored
                    report("Retrying")
            pin(root, manifest, original, retry_flats, [replacements[i] for i in range(len(pending))], cancelled)
            return import_archive(root, progress, cancelled)
        #publish in the original observation order
        order = {item["id"]: index for index, item in enumerate(files)}
        for records in (provenance, damaged, unusable):
            records.sort(key=lambda record: order[record["id"]])
        if damaged or unusable:
            #stored sequence lists damaged frames apart
            gone = {entry["id"] for entry in damaged + unusable}
            manifest = {**manifest, "files": [item for item in files if item["id"] not in gone]}
            if damaged:
                manifest["damaged"] = damaged
            if unusable:
                manifest["unusable"] = unusable
            check_manifest(manifest)
            temporary = root / (MANIFEST + ".tmp")
            temporary.write_text(json.dumps(manifest))
            temporary.replace(root / MANIFEST)
        from .frame_checks import FRAME_CHECKS_VERSION
        cache.publish({**{k: v for k, v in manifest.items() if k != "files"}, "files": provenance,
                       "frame_checks_version": FRAME_CHECKS_VERSION,
                       "acknowledgement": ACKNOWLEDGEMENT, "imported_at": datetime.now(timezone.utc).isoformat()})
        if shared_sizes:
            logging.getLogger("uvicorn.error").info("NOIRLab reused %d public frames (%d bytes)",
                                                     len(shared_sizes), sum(shared_sizes))
        return checks
    except ArchiveUnavailable as error:
        if checks:
            remember_retry_warnings(cache.verified, checks)
        raise ValueError(f"{error} Verified {len(provenance):,} of {len(files):,} frames. Retry; completed frames are saved.") from error
