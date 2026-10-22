from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from threading import BoundedSemaphore

import requests

SOURCES = ("SPOC", "TESS-SPOC", "QLP")
MAST = "https://mast.stsci.edu/api/v0/invoke"
DOWNLOAD = "https://mast.stsci.edu/api/v0.1/Download/file"
COLUMNS = "obsid,target_name,sequence_number,provenance_name,t_exptime,dataURL,s_ra,s_dec,t_min,t_max"
_network = BoundedSemaphore(2)


class ArchiveError(ValueError):
    pass


def root() -> Path:
    path = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work"))) / "discovery"
    path.mkdir(parents=True, exist_ok=True)
    return path


def atomic_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".write-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def number(value):
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def tic_id(value) -> str:
    value = str(value).strip().upper().removeprefix("TIC").strip()
    if not re.fullmatch(r"[0-9]{1,13}", value) or int(value) < 1:
        raise ValueError("Enter a numeric TIC ID.")
    return str(int(value))


@contextmanager
def network_slot():
    if not _network.acquire(timeout=1):
        raise ArchiveError("The archive is busy. Try again shortly.")
    try:
        yield
    finally:
        _network.release()


def request_bytes(url: str, *, params=None, data=None, max_bytes=24 * 1024**2, timeout=35) -> bytes:
    # All callers supply fixed service origins; user-provided URLs are never fetched.
    with network_slot():
        for attempt in range(2):
            try:
                with requests.request("POST" if data else "GET", url, params=params, data=data,
                                      headers={"User-Agent": "ExoplanetWorld/1.0 (TESS research)"},
                                      timeout=(8, timeout), stream=True) as response:
                    response.raise_for_status()
                    chunks, size = [], 0
                    for chunk in response.iter_content(65536):
                        size += len(chunk)
                        if size > max_bytes:
                            raise ArchiveError("This archive product exceeds the discovery download budget.")
                        chunks.append(chunk)
                    return b"".join(chunks)
            except requests.RequestException as exc:
                if attempt:
                    raise ArchiveError("The archive service is temporarily unavailable. Retry shortly.") from exc
                time.sleep(.5)
    raise ArchiveError("Archive unavailable.")


def cached_json(key: str, ttl: int, operation):
    cache = root() / "cache"
    cache.mkdir(exist_ok=True)
    path = cache / (hashlib.sha256(key.encode()).hexdigest() + ".json")
    try:
        if time.time() - path.stat().st_mtime < ttl:
            return json.loads(path.read_text())
    except (OSError, ValueError):
        pass  # Another reader may have evicted a disposable entry.

    value = operation()
    trim_cache(reserve=len(json.dumps(value).encode('utf-8')))
    atomic_json(path, value)
    return value


def trim_cache(reserve=0):
    from .limits import CACHE_BYTES, FREE_BYTES, CapacityError
    cache = root() / "cache"
    cache.mkdir(exist_ok=True)
    files = []
    for path in cache.iterdir():
        try:
            if path.is_file() and not path.name.startswith("."):
                stat = path.stat()
                files.append((stat.st_mtime, stat.st_size, path))
        except FileNotFoundError:
            continue
    files.sort()
    total = sum(size for _, size, _ in files)
    # Only disposable discovery cache is removed; saved analyses and observations are untouched.
    for _, size, path in files:
        if total + reserve <= CACHE_BYTES and shutil.disk_usage(cache).free >= FREE_BYTES + reserve:
            break
        total -= size
        path.unlink(missing_ok=True)
    if total + reserve > CACHE_BYTES:
        raise CapacityError("This download exceeds the discovery cache budget.")
    if shutil.disk_usage(cache).free < FREE_BYTES + reserve:
        raise CapacityError("Discovery is waiting for free disk space.")


def mast(service: str, params: dict, page=1, size=40) -> dict:
    query = {"service": service, "params": params, "format": "json", "pagesize": size, "page": page}
    def fetch():
        try:
            result = json.loads(request_bytes(MAST, data={"request": json.dumps(query)}))
        except (ValueError, UnicodeError) as exc:
            raise ArchiveError("MAST returned an unreadable catalog. Retry shortly.") from exc
        if result.get("status") != "COMPLETE" or not isinstance(result.get("data"), list):
            raise ArchiveError("MAST could not complete this catalog search. Try a TIC ID or a narrower sector.")
        return result
    return cached_json("mast-v1:" + json.dumps(query, sort_keys=True), 3600, fetch)


def observations(tic: str = "", sector: int | None = None, source: str = "QLP", page=1, size=30):
    filters = [{"paramName": "provenance_name", "values": list(SOURCES) if source == "auto" else [source]}]
    if tic:
        filters.append({"paramName": "target_name", "values": [tic_id(tic)]})
    if sector is not None:
        filters.append({"paramName": "sequence_number", "values": [{"min": sector, "max": sector}]})
    return mast("Mast.Caom.Filtered", {"columns": COLUMNS, "filters": filters}, page, size)


def star_details(ids: list[str]):
    if not ids:
        return {}
    rows = mast("Mast.Catalogs.Filtered.Tic", {"columns": "*", "filters": [{"paramName": "ID", "values": ids}]}, size=max(40, len(ids)))["data"]
    return {tic_id(r["ID"]): {"tmag": number(r.get("Tmag")), "teff": number(r.get("Teff")), "radius": number(r.get("rad")),
                            "ra": number(r.get("ra")), "dec": number(r.get("dec")), "contamination": number(r.get("contratio")), "mass": number(r.get("mass")), "logg": number(r.get("logg")),
                            "metallicity": number(r.get("MH")), "radius_error": number(r.get("e_rad")), "mass_error": number(r.get("e_mass")), "teff_error": number(r.get("e_Teff"))} for r in rows}


def catalog(tic="", sector=98, source="QLP", page=1):
    payload = observations(tic, sector or None, source, page)
    groups = {}
    for row in payload["data"]:
        if not valid_light_curve(row):
            continue
        target = tic_id(row["target_name"])
        entry = groups.setdefault(target, {"tic": target, "sectors": set(), "sources": set()})
        entry["sectors"].add(int(row["sequence_number"]))
        entry["sources"].add(row["provenance_name"])
    warning = None
    try:
        details = star_details(list(groups))
    except ArchiveError:
        details = {}
        warning = "TIC stellar properties are temporarily unavailable. Light curves are still accessible."
    reported, checks = exofop_catalogs()
    known = {}
    for item in reported:
        known.setdefault(item["tic"].strip(), set()).add(item["source"])
    checked = all(c["status"] == "checked" for c in checks)
    rows = [{**row, "sectors": sorted(row["sectors"]), "sources": sorted(row["sources"]), **details.get(target, {}),
             "catalog_status": " / ".join(sorted(known[target])) if target in known else "No TOI / CTOI" if checked else "Lookup unavailable"} for target, row in groups.items()]
    paging = payload.get("paging", {})
    return {"targets": rows, "page": page, "has_more": page < int(paging.get("pagesFiltered", page)), "warning": warning,
            "source_url": "https://archive.stsci.edu/missions-and-data/tess"}


def valid_light_curve(row):
    uri = str(row.get("dataURL", ""))
    return (row.get("provenance_name") in SOURCES and re.fullmatch(r"\d+", str(row.get("target_name", "")))
            and uri.startswith(("mast:TESS/product/", "mast:HLSP/qlp/", "mast:HLSP/tess-spoc/"))
            and uri.endswith(("_lc.fits", "_llc.fits")))


def select_products(tic: str, sectors: list[int], source: str):
    result = observations(tic, source=source, size=500)
    if int(result.get("paging", {}).get("pagesFiltered", 1)) > 1:
        # Never silently truncate a target's products. Narrow by each requested sector.
        rows = []
        for sector in sectors:
            subset = observations(tic, sector, source, size=500)
            if int(subset.get("paging", {}).get("pagesFiltered", 1)) > 1:
                raise ArchiveError("This sector has too many products. Choose a specific pipeline.")
            rows.extend(subset["data"])
    else:
        rows = result["data"]
    by_sector = {}
    for row in rows:
        if not valid_light_curve(row) or tic_id(row["target_name"]) != tic:
            continue
        sector = int(row["sequence_number"])
        if sector not in sectors:
            continue
        by_sector.setdefault(sector, []).append(row)
    missing = sorted(set(sectors) - set(by_sector))
    if missing:
        raise ArchiveError("No public light curve for requested sector(s) " + ", ".join(map(str, missing)) + ". Choose sectors shown in the catalog.")
    selected = []
    for sector, rows in sorted(by_sector.items()):
        # One pipeline/cadence per sector prevents double-counting the same photons.
        def rank(row):
            version = re.search(r"_v(\d+)_", row["dataURL"])
            return (SOURCES.index(row["provenance_name"]), -int(version[1]) if version else 0,
                    float(row.get("t_exptime") or 9999), -int(row["obsid"]))
        selected.append(sorted(rows, key=rank)[0])
    return selected


def download_product(product: dict):
    if not valid_light_curve(product):
        raise ArchiveError("This is not a supported TESS light-curve product.")
    uri = product["dataURL"]
    trim_cache()
    path = root() / "cache" / (hashlib.sha256(uri.encode()).hexdigest() + ".fits")
    if not path.exists():
        content = request_bytes(DOWNLOAD, params={"uri": uri}, max_bytes=32 * 1024**2, timeout=60)
        if not content.startswith(b"SIMPLE"):
            raise ArchiveError("MAST returned an invalid FITS product. Retry later.")
        trim_cache(reserve=len(content))
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".fits-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
    os.utime(path, None)
    return path


def catalog_snapshot(key, load):
    """Share successful snapshots and outage backoff between search processes.

    A stale snapshot can identify a known object, but cannot establish absence.
    """
    cache = root() / "cache"
    cache.mkdir(exist_ok=True)
    path = cache / (hashlib.sha256(("catalog-v2:" + key).encode()).hexdigest() + ".json")
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        saved = {}
    now = time.time()
    if saved.get("retry_at", 0) > now:
        return saved
    if saved.get("status") == "checked" and now - saved.get("checked_at", 0) < 21600:
        return saved
    try:
        value = {**load(), "status": "checked", "checked_at": now}
    except (ArchiveError, UnicodeError, csv.Error, ValueError, KeyError, TypeError) as exc:
        logging.warning("Discovery catalog %s unavailable: %s", key, exc)
        value = {**saved, "status": "stale" if saved.get("rows") else "unavailable",
                 "rows": saved.get("rows", []), "retry_at": now + 3600, "error": str(exc)}
    trim_cache(reserve=len(json.dumps(value).encode()))
    atomic_json(path, value)
    return value


def parse_exofop(content, kind):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    reader.fieldnames = [name.strip() for name in (reader.fieldnames or [])]
    if not {"TIC ID", "Period (days)", kind}.issubset(reader.fieldnames):
        raise ArchiveError("ExoFOP returned an unexpected catalog format.")
    rows = [{"tic": tic_id(r["TIC ID"]), "name": f"{kind} {r[kind].strip()}",
             "period": number(r.get("Period (days)")),
             "epoch": number(r.get("Epoch (BJD)") or r.get("Transit Epoch (BJD)")),
             "disposition": r.get("TFOPWG Disposition") or r.get("User Disposition") or r.get("TESS Disposition")}
            for r in reader]
    if not rows:
        raise ArchiveError("ExoFOP returned an empty catalog.")
    return rows


def nasa_toi_catalog():
    url = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
    def load():
        query = "select tid,toi,pl_orbper,pl_tranmid,tfopwg_disp from toi"
        rows = json.loads(request_bytes(url, params={"query": query, "format": "json"}))
        if not isinstance(rows, list) or not rows:
            raise ArchiveError("NASA returned an unexpected TOI catalog.")
        return {"rows": [{"tic": tic_id(r["tid"]), "name": f"TOI {r['toi']}",
                          "period": number(r["pl_orbper"]), "epoch": number(r["pl_tranmid"]),
                          "disposition": r["tfopwg_disp"]} for r in rows],
                "url": "https://exoplanetarchive.ipac.caltech.edu/docs/API_TOI_columns.html",
                "provider": "NASA Exoplanet Archive", "scope": "TOI mirror; updated approximately weekly. Does not cover all CTOIs."}
    return catalog_snapshot("nasa-toi", load)


def exofop_catalogs():
    checks, signals = [], []
    for kind, url in [("TOI", "https://exofop.ipac.caltech.edu/tess/download_toi.php?sort=toi&output=csv"),
                      ("CTOI", "https://exofop.ipac.caltech.edu/tess/download_ctoi.php?sort=ctoi&output=csv")]:
        data = catalog_snapshot("exofop-" + kind, lambda: {"rows": parse_exofop(request_bytes(url), kind), "url": url, "provider": "ExoFOP"})
        if kind == "TOI" and data["status"] != "checked":
            fallback = nasa_toi_catalog()
            if fallback["status"] == "checked" or (not data["rows"] and fallback["rows"]):
                data = {**fallback, "primary_status": data["status"]}
        signals.extend({**r, "source": kind} for r in data["rows"])
        checks.append({"source": kind, "url": url, **{k: v for k, v in data.items() if k != "rows"}})
    return signals, checks


def known_signals(tic: str, sectors=None):
    all_signals, checks = exofop_catalogs()
    signals = [r for r in all_signals if r["tic"].strip() == tic]
    url = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
    try:
        def load_planets():
            query = f"select pl_name,pl_orbper,pl_tranmid from pscomppars where tic_id='TIC {tic}'"
            rows = json.loads(request_bytes(url, params={"query": query, "format": "json"}))
            if not isinstance(rows, list):
                raise ArchiveError("Unexpected planet catalog response")
            return {"checked_at": time.time(), "rows": rows}
        data = cached_json("confirmed-v1-" + tic, 21600, load_planets)
        signals.extend({"source": "Confirmed", "name": r["pl_name"], "period": number(r.get("pl_orbper")), "epoch": number(r.get("pl_tranmid")), "disposition": "Confirmed"} for r in data["rows"])
        checks.append({"source": "Confirmed", "status": "checked", "checked_at": data["checked_at"], "url": "https://exoplanetarchive.ipac.caltech.edu/"})
    except (ArchiveError, ValueError, KeyError, TypeError):
        checks.append({"source": "Confirmed", "status": "unavailable", "url": "https://exoplanetarchive.ipac.caltech.edu/"})
    if sectors:
        tces, check = tce_signals(tic, sectors)
        signals.extend(tces)
        checks.append(check)
    return {"signals": signals, "checks": checks, "lookup_version": 2, "exofop_url": f"https://exofop.ipac.caltech.edu/tess/target.php?id={tic}",
            "tce_url": "https://archive.stsci.edu/tess/bulk_downloads/bulk_downloads_tce.html"}


def parse_tce_xml(content: bytes, tic: str):
    from xml.etree import ElementTree
    if b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
        raise ArchiveError("Unsupported TCE XML content.")
    try:
        tree = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise ArchiveError("TCE XML could not be parsed.") from exc
    if str(tree.get("ticId")) != tic:
        raise ArchiveError("TCE report belongs to a different target.")
    signals = []
    for planet in tree.findall("{*}planetResults"):
        fit = planet.find("{*}allTransitsFit")
        if fit is None:
            continue
        values = {node.get("name"): number(node.get("value")) for node in fit.findall(".//{*}modelParameter")}
        period, epoch = values.get("orbitalPeriodDays"), values.get("transitEpochBtjd")
        if period and period > 0:
            signals.append({"source": "TCE", "name": f"TCE {tic}.{planet.get('planetNumber', '?')}",
                            "sectors_observed_raw": tree.get("sectorsObserved"),
                            "period": period, "epoch": epoch + 2457000 if epoch is not None else None, "disposition": "Automated signal; not a confirmed planet"})
    return signals


def tce_signals(tic: str, sectors: list[int]):
    url = "https://archive.stsci.edu/tess/bulk_downloads/bulk_downloads_tce.html"
    def load():
        observations_for_target = observations(tic, source="auto", size=500)
        if int(observations_for_target.get("paging", {}).get("pagesFiltered", 1)) > 1:
            raise ArchiveError("Too many observations to complete the TCE check.")
        products, queried = {}, set()
        for observation in observations_for_target["data"]:
            if observation.get("provenance_name") not in {"SPOC", "TESS-SPOC"} or int(observation.get("sequence_number") or 0) not in sectors:
                continue
            identity = (observation["provenance_name"], int(observation["sequence_number"]))
            if identity in queried:
                continue
            queried.add(identity)
            response = mast("Mast.Caom.Products", {"obsid": str(observation["obsid"])}, size=5000)
            if int(response.get("paging", {}).get("pagesFiltered", 1)) > 1:
                raise ArchiveError("TCE product listing was incomplete.")
            xml = [r for r in response["data"] if str(r.get("productFilename", "")).endswith("_dvr.xml")
                   and str(r.get("dataURI", "")).startswith(("mast:TESS/product/", "mast:HLSP/tess-spoc/"))]
            if xml:
                latest = max(xml, key=lambda r: r["productFilename"])
                products[latest["dataURI"]] = latest
        signals = []
        for uri in list(products)[:8]:
            content = request_bytes(DOWNLOAD, params={"uri": uri}, max_bytes=8 * 1024**2)
            signals.extend({**r, "uri": uri} for r in parse_tce_xml(content, tic))
        return {"signals": signals, "checked_at": time.time(), "reports": len(products)}
    try:
        result = cached_json("tce-v2:" + tic + ":" + ",".join(map(str, sorted(sectors))), 21600, load)
        return result["signals"], {"source": "TCE (selected sectors)", "status": "checked", "checked_at": result["checked_at"], "url": url,
                                   "scope": "MAST-indexed SPOC / TESS-SPOC DV XML for requested sectors", "reports": result["reports"]}
    except (ArchiveError, ValueError, KeyError, TypeError):
        return [], {"source": "TCE (selected sectors)", "status": "unavailable", "url": url}


def released_sectors():
    """Sector inventory from the mission's published light-curve download index."""
    url = "https://archive.stsci.edu/tess/bulk_downloads/bulk_downloads_ffi-tp-lc-dv.html"
    def fetch():
        content = request_bytes(url, max_bytes=2 * 1024**2)
        sectors = sorted({int(n) for n in re.findall(rb"tesscurl_sector_([0-9]+)_lc[.]sh", content) if 1 <= int(n) <= 999}, reverse=True)
        if not sectors:
            raise ArchiveError("MAST's released-sector index could not be read. No coverage was assumed.")
        return {"sectors": sectors, "url": url, "sha256": hashlib.sha256(content).hexdigest(), "checked_at": time.time()}
    return cached_json("released-tess-sectors-v1", 86400, fetch)
