"""public speculoos frames from eso archive"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import date, datetime, timedelta, timezone
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shutil
import statistics
import subprocess
from threading import BoundedSemaphore, Condition, Lock, Thread
import time
import warnings

import numpy as np
import requests
from astropy.io import fits
from astropy.utils.exceptions import AstropyUserWarning

from .executions import check_cancelled
from .fits_checksums import verified_datasum
from .eso_metadata import (FILTER_ERROR, OVERSCAN_ROWS, RAW_SECTION, RAW_SHAPE, TELESCOPES, TRIMMED_SHAPE,
                           acknowledgement, listing_filter_error, observed_at as header_time, validate_header)

SOURCE = "https://archive.eso.org"
TAP = SOURCE + "/tap_obs/sync"
FILE = "https://dataportal.eso.org/dataPortal/file/"
MANIFEST = "eso-source.json"
PROVENANCE = "eso-provenance.json"
DP_ID = re.compile(r"SPECU([1-4])\.(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{3})")
NAME = re.compile(r"SPECU[1-4]\.\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}\.\d{3}\.fits\.fz")
HEX = re.compile(r"[a-f0-9]{64}")
#longest public sequence is about 1200 frames
MAX_FRAMES = 3000
MAX_FILE = 24 * 1024**2        #one download is 3 to 8 mb
MAX_UNPACKED = 12 * 1024**2    #raw frame unpacks to 8562240 bytes
MAX_ROWS = 1_000_000           #public science frame count in december 2026
NIGHT_ROWS = 20_000
MAX_RESPONSE = 160 * 1024**2
CALIBRATION_FRAMES = 7         #calibration caps stacks at 32 million pixels
FOLDERS = {"science": "science", "bias": "bias", "dark": "darks", "flat": "flats"}
ENTRY_KEYS = {"id", "role", "filename", "url", "observed_at", "exposure", "filter", "estsize"}
TRANSFORM = "ESO .Z decompressed; overscan rows trimmed; lossless RICE"
RICE_TILE_ROWS = 128
MISSING_CALIBRATION = "SPECULOOS bias, dark or flat frames are missing for this night."
TOO_MANY = "Too many frames. Use the source archive for this night."
FEW = "Fewer than 10 frames in this sequence."
CHANGED = "This ESO sequence changed. Search again."
SITE_NAME = "Paranal"
#chile noon is around 16 utc
NIGHT_OFFSET = timedelta(hours=16)
SCIENCE_COLUMNS = ("dp_id, object, instrument, filter_path, exposure, mjd_obs, prog_id, release_date, "
                   "tel_airm_start, tel_ambi_fwhm_start, access_estsize, ra, dec")
CALIBRATION_COLUMNS = "dp_id, instrument, dp_type, filter_path, exposure, mjd_obs, release_date, access_estsize"
LAT, LON = math.radians(-24.6161111111), -70.3905555556
_turns = Condition()
_active_imports: set[Path] = set()
#shared by all concurrent eso imports
TRANSFER_LIMIT = 5
CONVERSION_LIMIT = 2
DOWNLOADS = BoundedSemaphore(TRANSFER_LIMIT)
CONVERSIONS = BoundedSemaphore(CONVERSION_LIMIT)
_frame_pool = ThreadPoolExecutor(max_workers=TRANSFER_LIMIT + CONVERSION_LIMIT, thread_name_prefix="eso-frame")
GZIP = shutil.which("gzip", path="/usr/bin:/bin")


class ArchiveUnavailable(ValueError):
    """temporary provider failure, pause indexing"""


class DamagedImage(ValueError):
    """bad download bytes, another may work"""


def query(target, night, instrument):
    target = str(target).strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+'()\-]{1,79}", target):
        raise ValueError("Enter a planet or host star.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(night)) or not 2016 <= date.fromisoformat(night).year <= 2100:
        raise ValueError("Choose a valid observing night.")
    if instrument not in TELESCOPES:
        raise ValueError("Choose a SPECULOOS-South telescope.")
    return {"target": target, "night": night, "instrument": instrument}


def stored_name(dp_id):
    if not DP_ID.fullmatch(dp_id):
        raise ValueError("ESO returned an unreadable frame list.")
    return dp_id.replace(":", "-") + ".fits.fz"


def frame_time(dp_id):
    match = DP_ID.fullmatch(dp_id)
    if not match:
        raise ValueError("ESO returned an unreadable frame list.")
    try:
        return datetime.fromisoformat(f"{match[2]}T{match[3]}:{match[4]}:{match[5]}.{match[6]}").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("ESO returned an unreadable frame list.") from None


def iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def night_of(moment):
    """observing night named by start date"""
    if isinstance(moment, str):
        moment = parse_time(moment)
    return (moment.astimezone(timezone.utc) - NIGHT_OFFSET).date().isoformat()


def night_start(night):
    return datetime.fromisoformat(night).replace(tzinfo=timezone.utc) + NIGHT_OFFSET


MJD_EPOCH = datetime(1858, 11, 17, tzinfo=timezone.utc)


def mjd(moment):
    return (moment - MJD_EPOCH).total_seconds() / 86400


def tap_rows(adql, maxrec, *, deadline=180):
    """rows of one sync tap query"""
    if type(maxrec) is not int or not 1 <= maxrec <= MAX_ROWS:
        raise ValueError("Invalid ESO result limit.")
    params = {"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "MAXREC": str(maxrec), "QUERY": adql}
    try:
        with requests.get(TAP, params=params, stream=True, timeout=(10, 60), allow_redirects=False) as response:
            status = response.status_code
            if status in (408, 429) or status >= 500:
                raise ArchiveUnavailable("ESO archive search is unavailable. Try again later.")
            if status != 200:
                raise ValueError("ESO archive rejected the search.")
            content, total, started = [], 0, time.monotonic()
            for chunk in response.iter_content(1024 * 1024):
                total += len(chunk)
                if total > MAX_RESPONSE:
                    raise ValueError("ESO returned more rows than one search can list.")
                if time.monotonic() - started > deadline:
                    raise ArchiveUnavailable("ESO archive search timed out. Try again later.")
                content.append(chunk)
    except requests.RequestException as error:
        raise ArchiveUnavailable("ESO archive search is unavailable. Try again later.") from error
    try:
        text = b"".join(content).decode("utf-8")
    except UnicodeError as error:
        raise ArchiveUnavailable("ESO returned an unreadable search result. Try again later.") from error
    del content
    if text.lstrip().startswith("<"):
        #tap errors come back as votable
        raise ArchiveUnavailable("ESO archive search is unavailable. Try again later.")
    reader = csv.reader(io.StringIO(text))
    columns = next(reader, None)
    if not columns:
        raise ArchiveUnavailable("ESO returned an empty search result. Try again later.")
    count = 0
    for values in reader:
        if len(values) != len(columns):
            raise ArchiveUnavailable("ESO returned an incomplete search result. Try again later.")
        count += 1
        yield dict(zip(columns, values))
    if count >= maxrec:
        #service hits maxrec silently
        raise ValueError("ESO returned more rows than one search can list.")


def tap(adql, maxrec=NIGHT_ROWS):
    return list(tap_rows(adql, maxrec))


_labels = {}


def label_host(label):
    """catalogue name of eso object label"""
    if not isinstance(label, str):
        return None
    from .lco_host_catalog import archive_host, archive_target, catalog
    from .catalog_targets import planet_host
    _, hosts, _ = catalog()
    cached = _labels.get(label)
    if cached is not None and cached[0] is hosts:
        return cached[1]
    name = re.sub(r"^ch_", "", label.strip(), flags=re.I).strip()
    key = target = None
    if 2 <= len(name) <= 80:
        key = archive_host(name)
        if key is not None:
            target = name if planet_host(name) else hosts[key]["name"]
        elif (match := re.fullmatch(r"(.*\d)[ _-]?([b-i])", name, re.I)) and (
                key := archive_host(f"{match[1]} {match[2].lower()}")) is not None:
            target = f"{hosts[key]['name']} {match[2].lower()}"
        elif (match := re.fullmatch(r"(.*\d)[ _-]?[b-i]{2}", name, re.I)) and (key := archive_host(match[1])) is not None:
            target = hosts[key]["name"]  #several planets, name host only
    identity = None
    if key is not None:
        host = hosts[key]
        status = archive_target(target).get("status")
        identity = {"key": key, "target": target, "host": host["name"], "host_status": host["status"],
                    **({"status": status} if status else {})}
    if len(_labels) > 4096:
        _labels.clear()
    _labels[label] = (hosts, identity)
    return identity


def public(row, now):
    try:
        return parse_time(row["release_date"].strip()) <= now
    except (KeyError, ValueError, AttributeError):
        return False


def frame_entry(row, role):
    dp_id = row["dp_id"].strip()
    moment = frame_time(dp_id)
    try:
        exposure = float(row["exposure"])
        estsize = int(row.get("access_estsize") or 0)
        drift = abs(float(row["mjd_obs"]) - mjd(moment)) * 86400
    except (KeyError, TypeError, ValueError):
        raise ValueError("ESO returned an unreadable frame list.") from None
    if (row.get("instrument", "").strip() != "SPECULOOS" + dp_id[5] or not math.isfinite(exposure)
            or not 0 <= exposure <= 3600 or estsize < 0 or not drift < 1):
        raise ValueError("ESO returned an unreadable frame list.")
    return {"id": dp_id, "role": role, "filename": stored_name(dp_id), "url": FILE + dp_id,
            "observed_at": iso(moment), "exposure": exposure, "filter": row.get("filter_path", "").strip(),
            "estsize": estsize}


def sequence_id(files):
    stable = sorted((f["id"], f["observed_at"], f["exposure"], f["filter"]) for f in files if f["role"] == "science")
    return hashlib.sha256(json.dumps(stable).encode()).hexdigest()


def airmass(ra, dec, moment):
    """hardie airmass from j2000 coordinates"""
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        return None
    days = mjd(moment) - 51544.5
    lst = math.radians((280.46061837 + 360.98564736629 * days + LON) % 360)
    hour = lst - math.radians(ra)
    declination = math.radians(dec)
    altitude = math.sin(LAT) * math.sin(declination) + math.cos(LAT) * math.cos(declination) * math.cos(hour)
    if altitude < .1:
        return None
    secant = 1 / altitude - 1
    return 1 + secant - .0018167 * secant - .002875 * secant**2 - .0008083 * secant**3


def _number(text, low, high):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and low <= value <= high else None


def _group(rows, *, now=None, files=True):
    """yield label and run per sequence"""
    now = now or datetime.now(timezone.utc)
    groups = {}
    for row in rows:
        identity = label_host(row.get("object", ""))
        if identity is None or not public(row, now):
            continue
        entry = frame_entry(row, "science")
        if entry["exposure"] <= 0:
            continue
        instrument = "SPECULOOS" + entry["id"][5]
        programme = row.get("prog_id", "").strip()
        key = (instrument, identity["key"], entry["filter"], entry["exposure"], night_of(entry["observed_at"]), programme)
        group = groups.setdefault(key, {"labels": Counter(), "frames": [], "airmass": [], "seeing": []})
        group["labels"][row["object"]] += 1
        group["frames"].append(entry if files else (entry["id"], entry["observed_at"], entry["exposure"], entry["filter"]))
        measured = _number(row.get("tel_airm_start"), 1, 10)
        ra, dec = _number(row.get("ra"), 0, 360), _number(row.get("dec"), -90, 90)
        computed = airmass(ra, dec, parse_time(entry["observed_at"])) if ra is not None and dec is not None else None
        if (measured or computed) is not None:
            group["airmass"].append(measured or computed)
        seeing = _number(row.get("tel_ambi_fwhm_start"), .01, 20)
        if seeing is not None:
            group["seeing"].append(seeing)
    for (instrument, _, band, exposure, night, programme), group in groups.items():
        label = min(group["labels"], key=lambda name: (-group["labels"][name], name))
        identity = label_host(label)
        frames = group["frames"]
        if files:
            frames.sort(key=lambda f: (f["observed_at"], f["id"]))
            light = frames
        else:
            frames.sort(key=lambda f: (f[1], f[0]))
            light = [{"id": f[0], "observed_at": f[1], "exposure": f[2], "filter": f[3], "role": "science"} for f in frames]
        start, end = light[0]["observed_at"], light[-1]["observed_at"]
        error = listing_filter_error(band) or (TOO_MANY if len(frames) > MAX_FRAMES else None)
        if len(frames) < 10:
            error = FEW
        run = {"id": sequence_id(light), "provider": "eso", "target": identity["target"], "host": identity["host"],
               "host_status": identity["host_status"], **({"status": identity["status"]} if "status" in identity else {}),
               "night": night, "telescope": "SPECULOOS-South " + TELESCOPES[instrument][1], "site": SITE_NAME,
               "camera": instrument, "filter": band, "exposure": exposure, "dataset_scope": programme,
               "frames": len(frames), "darks": 0, "calibrated": False, "start": start, "end": end,
               "span_minutes": round((parse_time(end) - parse_time(start)).total_seconds() / 60, 1),
               "airmass_min": round(min(group["airmass"]), 3) if group["airmass"] else None,
               "airmass_max": round(max(group["airmass"]), 3) if group["airmass"] else None,
               "seeing": round(statistics.median(group["seeing"]), 2) if group["seeing"] else None,
               "programme": programme, "import_error": error,
               "query": {"target": identity["target"], "night": night, "instrument": instrument}}
        if files:
            run["science_files"] = [f["filename"] for f in frames]
            run["files"] = frames
        yield label, run


def group_runs(rows, *, now=None):
    runs = [run for _, run in _group(rows, now=now)]
    return sorted(runs, key=lambda r: (r["start"], r["camera"], r["filter"]), reverse=True)


def index_runs(*, now=None):
    """all public host sequences from one query"""
    now = now or datetime.now(timezone.utc)
    scanned = 0

    def rows():
        nonlocal scanned
        for row in tap_rows(f"SELECT {SCIENCE_COLUMNS} FROM dbo.raw WHERE instrument LIKE 'SPECULOOS%' "
                            f"AND dp_cat = 'SCIENCE' AND release_date < '{now.strftime('%Y-%m-%dT%H:%M:%S')}'", MAX_ROWS):
            scanned += 1
            yield row

    records = [{**run, "object": label} for label, run in _group(rows(), now=now, files=False)]
    return records, scanned


def _selection_rows(instrument, night):
    if instrument not in TELESCOPES:
        raise ValueError("Choose a SPECULOOS-South telescope.")
    start = night_start(night)
    #pad window, dp_id time decides membership
    low, high = mjd(start) - .01, mjd(start + timedelta(days=1)) + .01
    before, after = mjd(start - timedelta(days=1)), mjd(start + timedelta(days=2))
    rows = tap(f"SELECT {SCIENCE_COLUMNS}, dp_type, dp_cat FROM dbo.raw "
               f"WHERE instrument = '{instrument}' AND mjd_obs >= {before:.6f} AND mjd_obs < {after:.6f} "
               f"AND (dp_cat = 'CALIB' OR (dp_cat = 'SCIENCE' AND mjd_obs >= {low:.6f} AND mjd_obs < {high:.6f}))",
               2 * NIGHT_ROWS)
    groups = {"SCIENCE": [], "CALIB": []}
    for row in rows:
        group = groups.get(row.get("dp_cat", "").strip())
        if group is None or row.get("instrument", "").strip() != instrument:
            raise ArchiveUnavailable("ESO returned an incomplete search result. Try again later.")
        group.append(row)
        #preserve each original query limit
        if len(group) >= NIGHT_ROWS:
            raise ValueError("ESO returned more rows than one search can list.")
    return groups["SCIENCE"], groups["CALIB"]


def calibration_for(run, *, now=None):
    """bias, dark and flat frames per sequence"""
    now = now or datetime.now(timezone.utc)
    instrument, night = run["camera"], run["night"]
    if instrument not in TELESCOPES or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(night)):
        raise ValueError("Invalid ESO sequence.")
    start = night_start(night)
    low, high = mjd(start - timedelta(days=1)), mjd(start + timedelta(days=2))
    rows = tap(f"SELECT {CALIBRATION_COLUMNS} FROM dbo.raw WHERE instrument = '{instrument}' AND dp_cat = 'CALIB' "
               f"AND mjd_obs >= {low:.6f} AND mjd_obs < {high:.6f}", NIGHT_ROWS)
    return _choose_calibration(run, rows, now)


def _choose_calibration(run, rows, now):
    night, band, exposure = run["night"], run["filter"], float(run["exposure"])
    middle = parse_time(run["start"]) + (parse_time(run["end"]) - parse_time(run["start"])) / 2
    pools = {"bias": [], "dark": [], "flat": []}
    for row in rows:
        kind = row.get("dp_type", "").strip().upper()
        role = {"BIAS": "bias", "DARK": "dark", "FLAT": "flat"}.get(kind)
        if role is None or not public(row, now):
            continue
        entry = frame_entry(row, role)
        if ((role == "bias") != (entry["exposure"] == 0) or role != "flat" and entry["filter"]
                or role == "flat" and entry["filter"] != band):
            continue
        pools[role].append(entry)

    def distance(entry):
        return abs((parse_time(entry["observed_at"]) - middle).total_seconds())

    chosen = {
        "bias": sorted(pools["bias"], key=lambda e: (distance(e), e["id"])),
        "dark": sorted(pools["dark"], key=lambda e: (night_of(e["observed_at"]) != night,
                                                     abs(e["exposure"] - exposure), distance(e), e["id"])),
        "flat": sorted(pools["flat"], key=lambda e: (distance(e), e["id"])),
    }
    if not all(chosen.values()):
        raise ValueError(MISSING_CALIBRATION)
    return [entry for role in ("bias", "dark", "flat")
            for entry in sorted(chosen[role][:CALIBRATION_FRAMES], key=lambda e: (e["observed_at"], e["id"]))]


class Archive:
    def listing(self, target=None, night=None, *, background=True):
        from .eso_recent import search
        return search(target, night, background=background)

    def select(self, run_id, search, *, fresh=True, now=None):
        """current archive state of indexed sequence"""
        if not isinstance(run_id, str) or not HEX.fullmatch(run_id):
            raise ValueError("Choose an ESO sequence from the results.")
        search = query(**search)
        now = now or datetime.now(timezone.utc)
        science, calibration_rows = _selection_rows(search["instrument"], search["night"])
        run = next((r for r in group_runs(science, now=now) if r["id"] == run_id), None)
        if run is None or (run["night"], run["camera"]) != (search["night"], search["instrument"]):
            raise ValueError(CHANGED)
        if run["import_error"]:
            raise ValueError(run["import_error"])
        calibration = _choose_calibration(run, calibration_rows, now)
        return {**run, "darks": sum(entry["role"] == "dark" for entry in calibration),
                "files": run["files"] + calibration, "rice_tile_rows": RICE_TILE_ROWS}


archive = Archive()


def decompress(data, limit=None, timeout=60):
    """unpack .z bytes with gzip"""
    limit = MAX_UNPACKED if limit is None else limit
    if GZIP is None:
        raise ValueError("The worker needs gzip to unpack ESO images.")
    process = subprocess.Popen([GZIP, "-dc"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def feed():
        try:
            process.stdin.write(data)
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass

    writer = Thread(target=feed, daemon=True)
    writer.start()
    chunks, total, started = [], 0, time.monotonic()
    try:
        while chunk := process.stdout.read(1024 * 1024):
            total += len(chunk)
            if total > limit:
                raise DamagedImage("ESO image exceeds the supported size.")
            if time.monotonic() - started > timeout:
                raise DamagedImage("ESO image could not be unpacked in time. Retry the import.")
            chunks.append(chunk)
        try:
            status = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise DamagedImage("ESO image could not be unpacked in time. Retry the import.") from error
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()
        writer.join(timeout=5)
    if status != 0:
        raise DamagedImage("ESO returned a damaged image. Retry the import.")
    return b"".join(chunks)


def check_frame(header, expected, *, host=None, programme=None):
    """header matches selected archive frame"""
    from .eso_metadata import _text
    role = expected["role"]
    validate_header(header, role)
    try:
        offset = abs((header_time(header).replace(tzinfo=timezone.utc) - parse_time(expected["observed_at"])).total_seconds())
        exposure = float(header["EXPTIME"])
    except (KeyError, TypeError, ValueError):
        offset = exposure = math.inf
    identity = label_host(_text(header, "OBJECT")) if role == "science" else None
    if (_text(header, "ARCFILE") != expected["id"] + ".fits"
            or _text(header, "INSTRUME").upper() != "SPECULOOS" + expected["id"][5]
            or not offset < 1 or not abs(exposure - expected["exposure"]) <= .01
            or role in ("science", "flat") and _text(header, "FILTER") != expected["filter"]
            or role == "science" and host is not None and (identity is None or identity["host"] != host)
            or role == "science" and programme is not None and _text(header, "ESO OBS PROG ID") != programme):
        raise ValueError("An ESO image does not match the selected sequence.")


def _valid_datasum(raw, layout, header):
    return verified_datasum(raw, layout, header) is not None


def transcode(data, expected, *, host=None, programme=None, inspect=False, tile_rows=RICE_TILE_ROWS):
    """z bytes to lossless rice fits"""
    if len(data) > MAX_FILE:
        raise ValueError("ESO image exceeds the supported size.")
    if data[:2] != b"\x1f\x9d":
        raise DamagedImage("ESO returned a damaged image. Retry the import.")
    raw = decompress(data)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", AstropyUserWarning)  #truncation checked below
            hdus = fits.open(io.BytesIO(raw), memmap=False, do_not_scale_image_data=True, lazy_load_hdus=False)
    except (OSError, ValueError) as error:
        raise DamagedImage("ESO returned an unreadable FITS image. Retry the import.") from error
    with hdus:
        primary = hdus[0]
        if len(hdus) != 1 or primary.header.get("NAXIS") != 2:
            raise ValueError("This ESO file is not a single SPECULOOS image.")
        layout = primary.fileinfo()
        if len(raw) < layout["datLoc"] + layout["datSpan"]:
            raise DamagedImage("ESO returned an incomplete image. Retry the import.")
        header = primary.header
        if (header.get("NAXIS1"), header.get("NAXIS2")) != RAW_SHAPE:
            raise ValueError("This SPECULOOS image geometry is not verified yet.")
        check_frame(header, expected, host=host, programme=programme)
        #datasum is the end to end check
        if not _valid_datasum(raw, layout, header):
            raise DamagedImage("An ESO image failed its checksum. Retry the import.")
        if header.get("BSCALE", 1) != 1 or header.get("BZERO") != 32768:
            raise ValueError("This SPECULOOS pixel encoding is not verified yet.")
        stored = primary.data
        if stored.dtype.kind != "i" or stored.dtype.itemsize != 2 or stored.shape != RAW_SHAPE[::-1]:
            raise ValueError("This SPECULOOS pixel encoding is not verified yet.")
        #stored plus 32768 gives unsigned counts
        pixels = stored[OVERSCAN_ROWS:RAW_SHAPE[1] - OVERSCAN_ROWS].astype(np.uint16)
        pixels += np.uint16(32768)
        output = header.copy()
    for key in ("SIMPLE", "BITPIX", "NAXIS", "NAXIS1", "NAXIS2", "EXTEND", "BZERO", "BSCALE", "CHECKSUM", "DATASUM"):
        output.remove(key, ignore_missing=True, remove_all=True)
    if "CRPIX2" in output:
        output["CRPIX2"] = float(output["CRPIX2"]) - OVERSCAN_ROWS
    if "IMAGEH" in output:
        output["IMAGEH"] = TRIMMED_SHAPE[1]
    output["RAWSEC"] = (RAW_SECTION, "Raw pixels kept; overscan rows removed")
    output["SRCSHA"] = hashlib.sha256(data).hexdigest()  #sha256 of the eso download
    for line in ("Exoplanet World: ESO .Z file unpacked; raw rows 1-20 and 2069-2088",
                 "(overscan) removed; pixel values unchanged; CRPIX2 shifted by -20.",
                 "Stored with lossless RICE compression."):
        output.add_history(line)
    buffer = io.BytesIO()
    #keep older manifests byte reproducible
    tile_shape = (tile_rows, pixels.shape[1]) if tile_rows else None
    compressed = fits.CompImageHDU(data=pixels, header=output, compression_type="RICE_1", tile_shape=tile_shape)
    fits.HDUList([fits.PrimaryHDU(), compressed]).writeto(buffer, output_verify="exception")
    result = buffer.getvalue()
    if len(result) > MAX_FILE:
        raise ValueError("ESO image exceeds the supported size.")
    with fits.open(io.BytesIO(result), memmap=False) as check:
        if len(check) != 2:
            raise ValueError("Lossless compression check failed.")
        #capture cards before pixel scaling
        saved = check[1].header.copy()
        if check[1].data.dtype != np.uint16 or not np.array_equal(check[1].data, pixels):
            raise ValueError("Lossless compression check failed.")
        if inspect:
            from .frame_checks import image_warning
            #reuse pixels from lossless verification
            return result, saved, image_warning(check[1]) if expected["role"] == "science" else None
    return result, saved


def stored_header(data, expected, *, host=None, programme=None):
    """header and digest of stored frame"""
    try:
        with fits.open(io.BytesIO(data), memmap=False) as hdus:
            if len(hdus) != 2 or not isinstance(hdus[1], fits.CompImageHDU):
                raise ValueError()
            header = hdus[1].header.copy()
    except (OSError, ValueError, TypeError) as error:
        raise ValueError("Saved ESO downloads differ from the selected sequence. Start a new import.") from error
    if (header.get("NAXIS1"), header.get("NAXIS2")) != TRIMMED_SHAPE or not HEX.fullmatch(str(header.get("SRCSHA", ""))):
        raise ValueError("Saved ESO downloads differ from the selected sequence. Start a new import.")
    check_frame(header, expected, host=host, programme=programme)
    return header, header["SRCSHA"]


def download_plan(manifest):
    """validate manifest, files in download order"""
    files = manifest.get("files")
    if (manifest.get("provider") != "eso" or not HEX.fullmatch(str(manifest.get("id", "")))
            or "rice_tile_rows" in manifest and (type(manifest["rice_tile_rows"]) is not int or manifest["rice_tile_rows"] != RICE_TILE_ROWS)
            or manifest.get("camera") not in TELESCOPES
            or not isinstance(files, list) or not 10 <= len(files) <= MAX_FRAMES + 3 * CALIBRATION_FRAMES):
        raise ValueError("The ESO frame list does not match the selected sequence.")
    roles = Counter()
    for frame in files:
        if (not isinstance(frame, dict) or set(frame) != ENTRY_KEYS or frame["role"] not in FOLDERS
                or not isinstance(frame["id"], str) or not DP_ID.fullmatch(frame["id"])
                or frame["filename"] != stored_name(frame["id"]) or not NAME.fullmatch(frame["filename"])
                or frame["url"] != FILE + frame["id"] or frame["observed_at"] != iso(frame_time(frame["id"]))
                or type(frame["exposure"]) not in (int, float) or not math.isfinite(frame["exposure"])
                or (frame["role"] == "bias") != (frame["exposure"] == 0) or not 0 <= frame["exposure"] <= 3600
                or not isinstance(frame["filter"], str) or type(frame["estsize"]) is not int or frame["estsize"] < 0
                or frame["id"][5] != str(manifest.get("camera", ""))[-1:]):
            raise ValueError("The ESO frame list does not match the selected sequence.")
        roles[frame["role"]] += 1
    science = [frame for frame in files if frame["role"] == "science"]
    if (len({frame["id"] for frame in files}) != len(files) or sequence_id(files) != manifest["id"]
            or not 10 <= roles["science"] <= MAX_FRAMES
            or any(not 1 <= roles[role] <= CALIBRATION_FRAMES for role in ("bias", "dark", "flat"))
            or any(frame["filter"] != manifest.get("filter") for frame in files if frame["role"] in ("science", "flat"))
            or any(frame["filter"] for frame in files if frame["role"] in ("bias", "dark"))
            or any(frame["exposure"] != manifest.get("exposure") for frame in science)):
        raise ValueError("The ESO frame list does not match the selected sequence.")
    if listing_filter_error(manifest.get("filter")):
        raise ValueError(FILTER_ERROR)
    return files


DOWNLOAD_ATTEMPTS, DOWNLOAD_WAITS = 4, (2, 5, 15)


def read_response(response, limit, cancelled=None, *, deadline=300):
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("ESO did not return the requested data.")
    declared = response.headers.get("Content-Length")
    content, total, started = [], 0, time.monotonic()
    for chunk in response.iter_content(256 * 1024):
        check_cancelled(cancelled)
        total += len(chunk)
        if total > limit:
            raise ValueError("ESO image exceeds the supported size.")
        if time.monotonic() - started > deadline:
            raise requests.Timeout("ESO download exceeded its time limit.")
        content.append(chunk)
    if declared is not None and declared.isdigit() and int(declared) != total:
        raise requests.ConnectionError("ESO ended the download early.")
    return b"".join(content)


@contextmanager
def _slot(semaphore, cancelled):
    while not semaphore.acquire(timeout=.25):
        check_cancelled(cancelled)
    try:
        check_cancelled(cancelled)
        yield
    finally:
        semaphore.release()


@contextmanager
def _transfer_sessions():
    idle, lock = [], Lock()
    with ExitStack() as opened:
        @contextmanager
        def borrow(stopped):
            with _slot(DOWNLOADS, stopped):
                #reuse connections within this import
                with lock:
                    session = idle.pop() if idle else opened.enter_context(requests.Session())
                try:
                    yield session
                finally:
                    with lock:
                        idle.append(session)

        yield borrow


@contextmanager
def _import_turn(root, progress, cancelled):
    from .lco_resources import overlap_downloads
    while True:
        check_cancelled(cancelled)
        with _turns:
            if not _active_imports or (len(_active_imports) == 1 and root not in _active_imports
                                      and overlap_downloads(TRANSFER_LIMIT - 1)):
                _active_imports.add(root)
                break
            _turns.wait(.25)
        progress(3, "Waiting for another ESO import")
    try:
        yield
    finally:
        with _turns:
            _active_imports.remove(root)
            _turns.notify_all()


def import_archive(root: Path, progress, cancelled):
    if not (root / MANIFEST).is_file() or (root / "dataset" / PROVENANCE).is_file():
        return
    with _import_turn(root.resolve(), progress, cancelled):
        #recheck publication after waiting
        if not (root / "dataset" / PROVENANCE).is_file():
            return _import_archive(root, progress, cancelled)


def _import_archive(root, progress, cancelled):
    from .archive_downloads import UNCHECKED, completed_downloads, remember_retry_warnings, retry_warning
    provenance, files = {}, []
    checks, remaining_cards = {}, 100_000
    try:
        manifest = json.loads((root / MANIFEST).read_text())
        files = download_plan(manifest)
        host, programme = manifest.get("host"), manifest.get("programme")
        acknowledgement(programme)
        from .lco_downloads import DownloadCache
        from .lco_resources import check_import_space
        cache = DownloadCache(root, manifest, provider="eso")
        total, setup = 0, None
        progress_lock = Lock()

        def report(action):
            with progress_lock:
                count = len(provenance)
                progress(3 + 12 * count // len(files), f"{action} ESO FITS {count} of {len(files)}")

        def fetch(index, _, stopped):
            check_cancelled(stopped)
            frame = files[index]
            saved = cache.read_verified(frame, MAX_FILE)
            if saved:
                return saved[0], saved[1], None, None, None
            attempt = 0
            #one dropped connection must not end import
            while True:
                try:
                    with transfer(stopped) as session, session.get(
                            frame["url"], stream=True, timeout=(10, 60), allow_redirects=False) as response:
                        data = read_response(response, MAX_FILE, stopped)
                    with _slot(CONVERSIONS, stopped):
                        stored, header, warning = transcode(data, frame, host=host, programme=programme, inspect=True,
                                                            tile_rows=manifest.get("rice_tile_rows"))
                    return stored, None, header["SRCSHA"], header, warning
                except requests.RequestException as error:
                    status = getattr(getattr(error, "response", None), "status_code", None)
                    if status in (401, 403, 404, 410):
                        raise ValueError("A selected ESO frame is no longer public. Search again.") from error
                    refused = status is not None and 400 <= status < 500 and status not in (408, 429)
                    if refused or attempt == DOWNLOAD_ATTEMPTS - 1:
                        raise ArchiveUnavailable("ESO could not deliver the next FITS frame.") from error
                except DamagedImage:
                    if attempt == DOWNLOAD_ATTEMPTS - 1:
                        raise
                report("Retrying")
                if stopped.wait(DOWNLOAD_WAITS[attempt]):
                    check_cancelled(stopped)
                attempt += 1

        report("Downloading")
        with _transfer_sessions() as transfer, completed_downloads(
                len(files), fetch, nullcontext, cancelled, _frame_pool,
                check_first=True, pipeline=True, extra_buffers=CONVERSION_LIMIT) as downloads:
            for index, (data, saved_digest, source_digest, header, warning) in downloads:
                check_cancelled(cancelled)
                frame = files[index]
                if saved_digest is not None:
                    header, source_digest = stored_header(data, frame, host=host, programme=programme)
                digest = saved_digest or hashlib.sha256(data).hexdigest()
                signature = tuple(str(header.get(key, "")).strip().upper()
                                  for key in ("INSTRUME", "TELESCOP", "XBINNING", "YBINNING", "NAXIS1", "NAXIS2", "RAWSEC"))
                if setup and signature != setup:
                    raise ValueError("ESO sequence mixes detector configurations. No frames were skipped.")
                setup = signature
                total += len(data)
                check_import_space(root, len(files), *TRIMMED_SHAPE, downloaded=len(provenance) + 1,
                                   total_bytes=total, written_bytes=cache.written_bytes)
                name = FOLDERS[frame["role"]] + "/" + frame["filename"]
                if saved_digest is None:
                    cache.write(frame, data, digest)
                if frame["role"] == "science":
                    receipt = cache.verified[name]
                    if saved_digest is not None:
                        warning = retry_warning(receipt)
                    if warning is not UNCHECKED:
                        #bound headers for long sequences
                        keep = len(header) <= remaining_cards
                        checks[receipt[0]] = (header if keep else None, warning)
                        if keep:
                            remaining_cards -= len(header)
                provenance[index] = {**{k: v for k, v in frame.items() if k != "url"},
                                     "path": name, "bytes": len(data), "sha256": digest,
                                     "source_sha256": source_digest, "transform": TRANSFORM}
                del data
                report("Checking saved" if saved_digest else "Downloading")
        check_cancelled(cancelled)
        published = [provenance[i] for i in range(len(files))]
        cache.publish({**{k: v for k, v in manifest.items() if k != "files"}, "files": published,
                       "acknowledgement": acknowledgement(programme),
                       "imported_at": datetime.now(timezone.utc).isoformat()})
        return checks
    except ArchiveUnavailable as error:
        if checks:
            remember_retry_warnings(cache.verified, checks)
        raise ValueError(f"{error} Verified {len(provenance):,} of {len(files):,} frames. Retry; completed frames are saved.") from error
