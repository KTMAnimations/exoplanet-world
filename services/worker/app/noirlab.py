"""Public raw imaging from the NOIRLab Astro Data Archive: CTIO 0.9 m, CTIO 1.0 m Y4KCam, SOAR SOI.

API: https://astroarchive.noirlab.edu/api/docs/ (anonymous for public files).
A sequence is one night's object frames of one target, filter, exposure and
readout layout. Its identity is the SHA-256 of the sorted archive md5 list, so
the frames are pinned from listing to download. Each import stores the original
integer pixels without the overscan, as one lossless RICE-compressed image, and
the night's own bias, flat and (when present) dark frames for shared CCDProc
calibration. Nothing is subtracted or resampled here.
"""
from collections import Counter, OrderedDict
from datetime import date, datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import re
from statistics import median
from threading import Lock
import time
import warnings

import numpy as np
import requests
from astropy.io import fits

from .executions import check_cancelled
from .noirlab_metadata import (ACKNOWLEDGEMENT, BANDS, FILTER_ERROR, GEOMETRY_ERROR, LAYOUTS, PROFILES, SITES,
                               airmass, band, filter_label, layout_for, profile_for, row_layout, text)

SOURCE = "https://astroarchive.noirlab.edu"
API = SOURCE + "/api"
FIND = API + "/adv_search/find/"
MANIFEST = "noirlab-source.json"
PROVENANCE = "noirlab-provenance.json"
NAME = re.compile(r"noirlab-[a-f0-9]{32}\.fits\.fz")
MAX_FRAMES = 5000
MAX_FILE = 64 * 1024**2          # Unbinned Y4KCam frames are about 12-23 MB compressed.
MAX_ROWS = 20_000                # One search response; a night holds at most a few thousand files.
LOCK = Lock()
SUPPORTED = {("ct09m", "ccd_imager"), ("ct1m", "y4kcam"), ("soar", "soi")}
FOLDERS = {"science": "science", "bias": "bias", "dark": "darks", "flat": "flats"}
ROLES = {"object": "science", "zero": "bias", "bias": "bias", "dark": "dark",
         "flat": "flat", "dflat": "flat", "sflat": "flat", "dome flat": "flat", "sky flat": "flat"}
CALIBRATION_LIMIT = 7
STACK_PIXELS = 32_000_000        # calibration.py refuses len(group) * pixels above this.
MINIMUM_FRAMES = 10
HOST_RADIUS = .1                 # A sequence's median pointing must lie this close to the host (degrees).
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
MISSING_CALIBRATION = "NOIRLab bias or flat frames are missing for this night."
# Object frames labelled as calibrations (one 2009 SOI night files 90 "dflatI" frames as science).
CALIBRATION_LABEL = re.compile(r"(?:^|[^a-z])(?:d|dome|sky|tw|twilight)?[_\s-]?(?:flat|bias|zero|dark)", re.I)
NOT_PUBLIC = "This NOIRLab file is not public yet."


class ArchiveUnavailable(ValueError):
    """Temporary provider failure; pause shared indexing, preserve saved rows."""


class DamagedImage(ValueError):
    """The bytes received do not form the complete, checksummed archive file."""


def retrieve_url(md5):
    return f"{API}/retrieve/{md5}/"


def filename(md5):
    return f"noirlab-{md5}.fits.fz"


def run_id(md5s):
    return hashlib.sha256("\n".join(sorted(md5s)).encode()).hexdigest()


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
    """Archive requests. `on_request` is called before every request (the index budget)."""

    def __init__(self, session_factory=requests.Session):
        self.session_factory = session_factory
        self.headers = OrderedDict()
        self.lock = Lock()
        self.on_request = None

    def _call(self, method, url, **arguments):
        if self.on_request:
            self.on_request()
        try:
            with self.session_factory() as session:
                with session.request(method, url, stream=True, timeout=(10, 60), allow_redirects=False, **arguments) as response:
                    if response.status_code == 429 or response.status_code >= 500:
                        raise ArchiveUnavailable("NOIRLab's archive is unavailable. Try again later.")
                    if response.status_code == 400:
                        raise ValueError("NOIRLab rejected the archive search.")
                    if response.status_code in (403, 404):
                        raise ValueError("NOIRLab has no public record of this file.")
                    data = read_response(response, 96 * 1024**2)
            return json.loads(data)
        except requests.RequestException as error:
            raise ArchiveUnavailable("NOIRLab's archive is unavailable. Try again later.") from error
        except (UnicodeError, json.JSONDecodeError) as error:
            raise ArchiveUnavailable("NOIRLab returned an unreadable response. Try again later.") from error

    def find(self, search, outfields, limit=1000):
        """adv_search/find over files. Returns (rows, truncated)."""
        if type(limit) is not int or not 1 <= limit <= MAX_ROWS or not search or not outfields:
            raise ValueError("Invalid NOIRLab search.")
        data = self._call("POST", f"{FIND}?rectype=file&limit={limit}", json={"outfields": list(outfields), "search": search})
        if not isinstance(data, list) or not data or not isinstance(data[0], dict) or "PARAMETERS" not in data[0]:
            raise ArchiveUnavailable("NOIRLab returned an unreadable search result. Try again later.")
        rows = data[1:]
        if not all(isinstance(row, dict) and re.fullmatch(r"[a-f0-9]{32}", str(row.get("md5sum", ""))) for row in rows):
            raise ArchiveUnavailable("NOIRLab returned an unreadable search result. Try again later.")
        return rows, len(rows) >= limit

    def position_search(self, ra, dec, radius_deg=.05, night=None):
        """Raw object images of the supported imagers whose pointing lies within radius_deg (on one night if given)."""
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
        """Every raw file of one archive night (calendar date of the observing night), with indexed FITS keys."""
        if (telescope, instrument) not in SUPPORTED or not valid_night(night):
            raise ValueError("Invalid NOIRLab night.")
        rows, truncated = self.find([["telescope", telescope], ["instrument", instrument], ["proc_type", "raw"],
                                     ["caldat", night, night]], CORE_FIELDS + AUX_FIELDS[instrument], 2 * MAX_FRAMES)
        if truncated:
            raise ValueError("Too many frames in this NOIRLab night. Use the source archive.")
        if any(str(row.get("caldat")) != night or (row.get("telescope"), row.get("instrument")) != (telescope, instrument) for row in rows):
            raise ArchiveUnavailable("NOIRLab returned files from another night. Try again later.")
        return rows

    def header(self, md5):
        """Every HDU header of one file, as the archive indexes it (one request, cached)."""
        if not re.fullmatch(r"[a-f0-9]{32}", md5):
            raise ValueError("Invalid NOIRLab file.")
        with self.lock:
            if md5 in self.headers:
                self.headers.move_to_end(md5)
                return self.headers[md5]
        data = self._call("GET", f"{API}/header/{md5}/?format=json")
        if not isinstance(data, list) or not data or not all(isinstance(item, dict) for item in data):
            raise ArchiveUnavailable("NOIRLab returned an unreadable header. Try again later.")
        with self.lock:
            self.headers[md5] = data
            while len(self.headers) > 4096:
                self.headers.popitem(last=False)
        return data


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
    return (median(p[0] for p in positions), median(p[1] for p in positions)) if positions else None


def host_at(pointing):
    """The catalogue host nearest a sequence's median pointing, within HOST_RADIUS, or None.

    Observers labelled many sequences "pointing", "test" or "wasp"; the index finds
    those by position, and an import must name the same host.
    """
    if pointing is None:
        return None
    from .archive_host_positions import positions
    from .lco_host_catalog import catalog
    hosts = catalog()[1]
    nearest = min(((separation(pointing, place), key) for key, place in positions().items() if key in hosts), default=None)
    return hosts[nearest[1]] if nearest is not None and nearest[0] <= HOST_RADIUS else None


def candidate_nights(rows, minimum=5):
    """Nights a position search found near a host, with how many frames each."""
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
    """Exposure start (seconds since the epoch) from DATE-OBS, completing a bare date with TIME-OBS."""
    value = text(row.get("DATE-OBS"))
    if value and "T" not in value and text(row.get("TIME-OBS")):
        value = f"{value}T{text(row['TIME-OBS'])}"
    try:
        return stamp(value)
    except ValueError:
        return stamp(row.get("dateobs_min", ""))


def frame(row, today=None):
    """One archive row in a normalised form, or None for rows that cannot be part of an import."""
    profile = profile_for(row)
    role = ROLES.get(text(row.get("obs_type")).lower())
    if profile is None or role is None or text(row.get("proc_type")) != "raw" or text(row.get("prod_type") or "image") != "image":
        return None
    label = text(row.get("OBJECT"))
    if role == "flat" and "flat" not in label.lower() and text(row.get("obs_type")).lower() not in {"dflat", "dome flat"}:
        return None  # The 0.9 m archive files some galaxy frames as sky flats.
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
            "filter": BANDS[item["band"]] if item["band"] else item["label"], "bytes_expected": item["bytes"]}


def layout_pixels(layout):
    if layout:
        rows, columns = LAYOUTS[layout]["shape"]
        return rows * columns
    return 2028 * 2048  # Both SOI layouts give the same mosaic.


def calibration_for(run, rows=None, *, today=None, source=None):
    """At most seven bias, dark and flat frames each from the same night, readout and passband.

    Frames nearest in time are preferred; flats come first from the largest group
    with one exposure time (the observer's flat sequence rather than single tests).
    """
    rows = rows if rows is not None else (source or client).night_rows(run["query"]["telescope"], run["query"]["instrument"], run["night"])
    frames = [item for row in rows if (item := frame(row, today)) is not None and item["public"]]
    middle = (stamp(run["start"]) + stamp(run["end"])) / 2
    limit = max(0, min(CALIBRATION_LIMIT, STACK_PIXELS // layout_pixels(run.get("layout"))))
    # SOI rows carry no geometry (layout ""); select() reads the chosen frames' headers.
    same = [item for item in frames if item["layout"] in (run.get("layout"), "") and item["md5"] not in run["science_md5"]]
    groups = {
        "bias": sorted((item for item in same if item["role"] == "bias"), key=lambda item: (abs(item["observed"] - middle), item["md5"])),
        "dark": sorted((item for item in same if item["role"] == "dark"), key=lambda item: (abs(item["observed"] - middle), item["md5"])),
    }
    flats = [item for item in same if item["role"] == "flat" and item["exposure"] > 0 and item["band"] == run["band"]]
    sizes = Counter(round(item["exposure"], 2) for item in flats)
    groups["flat"] = sorted(flats, key=lambda item: (-sizes[round(item["exposure"], 2)], abs(item["observed"] - middle), item["md5"]))
    chosen = {role: sorted(items[:limit], key=lambda item: (item["observed"], item["md5"])) for role, items in groups.items()}
    if not chosen["bias"] or not chosen["flat"]:
        raise ValueError(MISSING_CALIBRATION)
    return chosen


def group_runs(rows, host=None, *, today=None, header=None):
    """Sequences in one night's rows. `host` ({"name", "status", "ra", "dec"}) keeps only sequences pointed at it.

    header(md5) may be given to read one header per sequence of at least ten frames
    whose filter or SOI layout the archive did not index; without it such
    sequences stay unscreened.
    """
    from .lco_host_catalog import archive_host, archive_target, catalog
    frames = [item for row in rows if (item := frame(row, today)) is not None]
    groups = {}
    for item in frames:
        if item["role"] == "science" and item["public"]:
            key = (item["telescope"], item["instrument"], item["night"], item["object"], round(item["exposure"], 2),
                   item["band"], item["label"], item["layout"], item["proposal"])
            groups.setdefault(key, []).append(item)
    runs = []
    for (telescope, instrument, night, label, exposure, code, archive_filter, layout, proposal), files in groups.items():
        files.sort(key=lambda item: (item["observed"], item["md5"]))
        pointing = pointing_of(files)
        if host is not None and (pointing is None or separation(pointing, (host["ra"], host["dec"])) > HOST_RADIUS):
            continue
        screened = True
        if header is not None and len(files) >= MINIMUM_FRAMES and (layout == "" or (code is None and not archive_filter)):
            try:
                headers = header(files[0]["md5"])
                merged = {**headers[0], **(headers[1] if len(headers) > 1 else {})}
                layout = layout_for(headers) if layout == "" else layout
                code, archive_filter = (band(merged), filter_label(merged)) if code is None and not archive_filter else (code, archive_filter)
            except ValueError:  # Unavailable or unreadable: list the sequence without a verdict.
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
                 else GEOMETRY_ERROR if layout is None else FILTER_ERROR if code is None
                 else "Fewer than 10 frames in this sequence." if len(files) < MINIMUM_FRAMES
                 else "Too many frames. Use the source archive for this night." if len(files) > MAX_FRAMES else None)
        start, end = files[0]["observed"], files[-1]["observed"]
        masses = [item["airmass"] for item in files if item["airmass"] is not None]
        seeing = [item["seeing"] for item in files if item["seeing"] is not None]
        run = {"id": run_id(item["md5"] for item in files), "provider": "noirlab", "target": label, **identity,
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
        if not error and layout is not None:
            try:
                chosen = calibration_for(run, rows, today=today)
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
    """Re-list the night, confirm the frames still hash to the run, and attach calibration frames by role."""
    source = source or client
    if not re.fullmatch(r"[a-f0-9]{64}", str(run_id_value)):
        raise ValueError("Choose a NOIRLab sequence from the results.")
    search = query(**search)
    rows = source.night_rows(search["telescope"], search["instrument"], search["night"])
    run = next((r for r in group_runs(rows, today=today, header=source.header) if r["id"] == run_id_value), None)
    if run is None or run["target"] != search["target"]:
        raise ValueError("This NOIRLab sequence changed. Search again.")
    if run["layout"] is None:
        raise ValueError(GEOMETRY_ERROR)
    if not run["screened"]:
        raise ArchiveUnavailable("NOIRLab could not describe this sequence. Try again later.")
    if run["import_error"]:
        raise ValueError(run["import_error"])
    chosen = calibration_for(run, rows, today=today)
    if search["instrument"] == "soi":
        # The archive does not index SOI readout geometry: read each chosen frame's header.
        for role in chosen:
            chosen[role] = [item for item in chosen[role] if layout_for(source.header(item["md5"])) == run["layout"]]
        if not chosen["bias"] or not chosen["flat"]:
            raise ValueError(MISSING_CALIBRATION)
    calibration = [entry(item) for role in ("bias", "dark", "flat") for item in chosen[role]]
    files = run["files"] + calibration
    if len(files) > MAX_FRAMES:
        raise ValueError("Too many frames. Use the source archive for this night.")
    return {**{k: v for k, v in run.items() if k not in {"science_md5"}}, "files": files, "darks": len(chosen["dark"]),
            "calibration": {role: len(items) for role, items in chosen.items()}, "acknowledgement": ACKNOWLEDGEMENT,
            "source_url": SOURCE + "/portal/search/"}


def label_key(value):
    return re.sub(r"[^a-z0-9]", "", text(value).lower())


def listing_run(run):
    """A sequence for search results: everything but the per-frame download list."""
    return {key: value for key, value in run.items() if key not in {"files", "science_md5"}}


class Archive:
    """Live searches by planet or host and night; imports always re-list the night (select)."""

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
            # One cone search on that night says which imagers pointed at the host;
            # the night's full listing then supplies sequences and calibration frames.
            described = {"key": key, "name": host["name"], "status": host["status"], "ra": located[0], "dec": located[1]}
            found, _ = source.position_search(located[0], located[1], .05, night)
            for item in candidate_nights(found, minimum=1):
                rows = source.night_rows(item["telescope"], item["instrument"], night)
                runs += group_runs(rows, described, today=today, header=source.header)
        else:
            # Not a catalogue host with a known position: match the archive's own target label.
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


# Transcoding -----------------------------------------------------------------

STRUCTURAL = re.compile(r"(SIMPLE|BITPIX|NAXIS\d*|EXTEND|BZERO|BSCALE|BLANK|PCOUNT|GCOUNT|XTENSION|CHECKSUM|DATASUM|"
                        r"EXTNAME|EXTVER|IMAGEID|INHERIT|NEXTEND|Z\w*|TFIELDS|TTYPE\d+|TFORM\d+|THEAP)")
WCS = re.compile(r"(CTYPE\d|CRVAL\d|CRPIX\d|CDELT\d|CROTA\d|CD\d_\d|PC\d_\d|PV\d_\d+|WCSDIM|WCSASTRM|WAT\d_\d+|"
                 r"LTV\d|LTM\d_\d|ATV\d|ATM\d_\d|DTV\d|DTM\d_\d|CUNIT\d|LONPOLE|LATPOLE|WCSNAME)")
SECTIONS = re.compile(r"(DATASEC|TRIMSEC|BIASSEC|DETSEC|CCDSEC|AMPSEC|ORIGSEC|DETSIZE|CCDSIZE|ROISEC\d+|[ABCDT]SEC\d\d)")
SITE_KEYS = {"LATITUDE", "LATITIDE", "LONGITUD", "LONGITUDE", "ALTITUDE", "HEIGHT", "ELEVATION", "OBS-LAT",
             "OBS-LONG", "OBS-ELEV", "SITELAT", "SITELONG", "SITEELEV"}


def verify_checksums(data):
    """Open the downloaded file and check every recorded FITS checksum."""
    if len(data) > MAX_FILE:
        raise ValueError("NOIRLab image exceeds the supported size.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with fits.open(io.BytesIO(data), memmap=False, lazy_load_hdus=False) as hdus:
                last = hdus[-1].fileinfo()
                if len(hdus) < 2 or len(data) < last["datLoc"] + last["datSpan"]:
                    raise DamagedImage("NOIRLab returned an incomplete image. Retry the import.")
                for hdu in hdus:
                    header = getattr(hdu, "_header", hdu.header)  # The stored (compressed) header holds the sums.
                    if ("DATASUM" in header and hdu.verify_datasum() != 1) or ("CHECKSUM" in header and hdu.verify_checksum() != 1):
                        raise DamagedImage("NOIRLab returned a damaged image. Retry the import.")
    except DamagedImage:
        raise
    except (OSError, ValueError, TypeError, IndexError) as error:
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
                    or SECTIONS.fullmatch(key) or key in SITE_KEYS):
                continue
            if key == "HISTORY":
                output.add_history(str(card.value))
                continue
            if number and any(other.get(key) != card.value for other in used[1:]):
                continue  # Amplifier-specific values (SOI gain, name, sections) describe one piece only.
            try:
                output[key] = (card.value, card.comment)
            except (ValueError, TypeError):
                continue  # A malformed original card is not carried over.
    profile = profile_for(output)
    site = SITES[profile["site"]]
    for key in ("GAIN", "RDNOISE", "SATURATE", "EQUINOX", "EPOCH"):
        try:
            float(output[key])
        except KeyError:
            pass
        except (TypeError, ValueError):
            del output[key]  # SOI writes "unknown".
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
                del output[key]  # SOI records an integer MJD.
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
    """One downloaded archive file -> (stored .fits.fz bytes, its single-image header).

    Checks the frame against the selection, trims to the verified light-sensitive
    sections and assembles amplifiers without changing any pixel value.
    """
    role = frame_entry["role"]
    if role not in FOLDERS:
        raise ValueError("Unexpected NOIRLab calibration role.")
    verify_checksums(data)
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
                    or (role == "bias") != (exposure == 0)):
                raise ValueError("A NOIRLab image does not match the selected sequence.")
            spec = LAYOUTS[key]
            pieces = []
            for index, (y0, y1, x0, x1), _, _ in spec["pieces"]:
                try:
                    pixels = hdus[index].data
                except Exception as error:
                    # Undecodable compressed tiles: the bytes, not the selection, are bad.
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
                        raise ValueError("A NOIRLab bias frame records light. Choose another night.")
                    if role == "flat" and (level - bias < 1000 or level > 50000):
                        raise ValueError("A NOIRLab flat frame is saturated or underexposed. Choose another night.")
            header = _merged_header(headers, key, frame_entry, role, code, source_sha, host)
    stored = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # Long original comments are shortened to fit their cards.
        fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(data=image, header=header, compression_type="RICE_1")]).writeto(
            stored, output_verify="silentfix")
    stored = stored.getvalue()
    with fits.open(io.BytesIO(stored), memmap=False) as check:
        if check[1].data.dtype != image.dtype or not np.array_equal(check[1].data, image):
            raise ValueError("Lossless compression check failed for a NOIRLab frame.")
        written = check[1].header.copy()
    return stored, written


def stored_header(stored):
    """The single-image header of a previously transcoded file (header only)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with fits.open(io.BytesIO(stored), memmap=False) as hdus:
            if len(hdus) != 2 or not isinstance(hdus[1], fits.CompImageHDU):
                raise ValueError("Saved NOIRLab frame is unreadable. Start a new import.")
            return hdus[1].header.copy()


# Import ----------------------------------------------------------------------

# Some archived files are damaged in NOIRLab's own copy: they match the archive's
# file size but whole rows of compressed tiles cannot be decoded (5 of 141 science
# frames on the 0.9 m WASP-19 night of 2018-01-06). No reader can recover them.
# A science frame is left out only when a second download returns the same bytes,
# and the omission is recorded; damaged calibration frames still stop the import.
DAMAGED_FRACTION = .1
DAMAGED = "NOIRLab's copy of more than one in ten frames in this sequence is damaged. Choose another night."


def damaged_limit(science_frames):
    return int(science_frames * DAMAGED_FRACTION)


def check_manifest(manifest):
    files, damaged = manifest.get("files"), manifest.get("damaged", [])
    if (not isinstance(files, list) or not files or len(files) > MAX_FRAMES or not isinstance(damaged, list)
            or any(not isinstance(item, dict) or item.get("role") != "science"
                   or not re.fullmatch(r"[a-f0-9]{32}", str(item.get("id"))) for item in damaged)):
        raise ValueError("The NOIRLab frame list does not match the selected sequence.")
    science = [item["id"] for item in files if item.get("role") == "science"]
    # Frames left out as damaged in the archive still belong to the selected sequence.
    if (manifest.get("provider") != "noirlab" or run_id(science + [item["id"] for item in damaged]) != manifest.get("id")
            or len(science) < MINIMUM_FRAMES or len(damaged) > damaged_limit(len(science) + len(damaged))):
        raise ValueError("The NOIRLab frame list does not match the selected sequence.")
    if not {"bias", "flat"} <= {item.get("role") for item in files}:
        raise ValueError(MISSING_CALIBRATION)
    if len({item["id"] for item in files}) != len(files) or manifest.get("layout") not in LAYOUTS:
        raise ValueError("The NOIRLab frame list does not match the selected sequence.")
    for item in files:
        if (item.get("role") not in FOLDERS or not re.fullmatch(r"[a-f0-9]{32}", str(item.get("id")))
                or item.get("filename") != filename(item["id"]) or not NAME.fullmatch(item["filename"])
                or item.get("url") != retrieve_url(item["id"])):
            raise ValueError("A NOIRLab download link does not match the selected frame.")
        stamp(item["observed_at"])
    return files


def import_archive(root: Path, progress, cancelled):
    if not (root / MANIFEST).is_file() or (root / "dataset" / PROVENANCE).is_file():
        return
    while not LOCK.acquire(timeout=.25):
        check_cancelled(cancelled)
        progress(3, "Waiting for another NOIRLab import")
    provenance, files, damaged = [], [], []
    try:
        manifest = json.loads((root / MANIFEST).read_text())
        files = check_manifest(manifest)
        from .lco_downloads import DownloadCache
        from .lco_resources import check_import_space
        from .archive_downloads import ordered_downloads
        cache = DownloadCache(root, manifest, provider="noirlab")
        total, signature, progress_lock = 0, None, Lock()
        target, layout, host = manifest.get("target"), manifest["layout"], manifest.get("host")

        def report(action):
            with progress_lock:
                progress(3 + 12 * len(provenance) // len(files), f"{action} NOIRLab FITS {len(provenance)} of {len(files)}")

        def download(item, session, stopped):
            attempt = 0
            while True:
                try:
                    with session.get(item["url"], stream=True, timeout=(10, 60), allow_redirects=False) as response:
                        if response.status_code == 403:
                            raise ValueError(NOT_PUBLIC)
                        if response.status_code in (404, 410):
                            raise ValueError("NOIRLab no longer serves this file. Search again.")
                        data = read_response(response, MAX_FILE, stopped)
                    if item.get("bytes_expected") and len(data) != item["bytes_expected"]:
                        # The archive md5sum predates header updates; its file size still holds.
                        raise DamagedImage("NOIRLab returned an incomplete image. Retry the import.")
                    verify_checksums(data)
                    return data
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

        def fetch(index, session, stopped):
            check_cancelled(stopped)
            item = files[index]
            saved = cache.read_verified(item, MAX_FILE)
            if saved:
                stored, digest = saved
                header = stored_header(stored)
                if (text(header.get("NLMD5")) != item["id"] or text(header.get("NLROLE")) != item["role"]
                        or text(header.get("NLLAYOUT")) != layout or not re.fullmatch(r"[a-f0-9]{64}", text(header.get("NLSRCSHA")))):
                    raise ValueError("Saved NOIRLab frames differ from the selected sequence. Start a new import.")
                return stored, header, text(header["NLSRCSHA"]), digest
            data = download(item, session, stopped)
            try:
                stored, header = transcode(data, item, target=target, layout=layout, host=host)
            except DamagedImage:
                again = download(item, session, stopped)
                if hashlib.sha256(again).digest() != hashlib.sha256(data).digest():
                    # A transfer fault: the archive's copy may be intact.
                    stored, header = transcode(again, item, target=target, layout=layout, host=host)
                    return stored, header, header["NLSRCSHA"], None
                if item["role"] != "science":
                    raise ValueError("NOIRLab's copy of a calibration frame for this night is damaged. Choose another night.") from None
                return None, None, hashlib.sha256(data).hexdigest(), None
            return stored, header, header["NLSRCSHA"], None

        report("Downloading")
        with ordered_downloads(len(files), fetch, requests.Session, cancelled) as downloads:
            for index, (stored, header, source_sha, saved_digest) in enumerate(downloads):
                check_cancelled(cancelled)
                item = files[index]
                if stored is None:
                    damaged.append({**{k: v for k, v in item.items() if k != "url"}, "source_sha256": source_sha})
                    if len(damaged) > damaged_limit(sum(entry["role"] == "science" for entry in files)):
                        raise ValueError(DAMAGED)
                    cache.names.discard(f"{FOLDERS[item['role']]}/{item['filename']}")
                    report("Downloading")
                    continue
                current = (text(header.get("NLLAYOUT")), header.get("NAXIS1"), header.get("NAXIS2"), text(header.get("CCDSUM")))
                if signature and current != signature:
                    raise ValueError("NOIRLab sequence mixes detector configurations. No frames were skipped.")
                signature = current
                digest = saved_digest or hashlib.sha256(stored).hexdigest()
                total += len(stored)
                check_import_space(root, len(files), header["NAXIS1"], header["NAXIS2"], downloaded=index + 1,
                                   total_bytes=total, written_bytes=cache.written_bytes)
                if saved_digest is None:
                    cache.write(item, stored, digest)
                provenance.append({**{k: v for k, v in item.items() if k != "url"},
                                   "path": f"{FOLDERS[item['role']]}/{item['filename']}", "bytes": len(stored),
                                   "sha256": digest, "source_sha256": source_sha, "transform": transform_note(layout)})
                report("Checking saved" if saved_digest else "Downloading")
        check_cancelled(cancelled)
        if damaged:
            # The stored sequence is what was imported: the selection keeps its
            # identity and lists the damaged frames apart from the frames received.
            kept = [item for item in files if item["id"] not in {entry["id"] for entry in damaged}]
            manifest = {**manifest, "files": kept, "damaged": damaged}
            check_manifest(manifest)
            temporary = root / (MANIFEST + ".tmp")
            temporary.write_text(json.dumps(manifest))
            temporary.replace(root / MANIFEST)
        cache.publish({**{k: v for k, v in manifest.items() if k != "files"}, "files": provenance,
                       "acknowledgement": ACKNOWLEDGEMENT, "imported_at": datetime.now(timezone.utc).isoformat()})
    except ArchiveUnavailable as error:
        raise ValueError(f"{error} Verified {len(provenance):,} of {len(files):,} frames. Retry; completed frames are saved.") from error
    finally:
        LOCK.release()
