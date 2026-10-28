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
from functools import lru_cache
from contextlib import contextmanager
from contextvars import ContextVar
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import urlparse

import requests

SOURCES = ("SPOC", "TESS-SPOC", "QLP")
MAST = "https://mast.stsci.edu/api/v0/invoke"
DOWNLOAD = "https://mast.stsci.edu/api/v0.1/Download/file"
COLUMNS = "obsid,target_name,sequence_number,provenance_name,t_exptime,dataURL,s_ra,s_dec,t_min,t_max"
_network = BoundedSemaphore(2)


class ArchiveError(ValueError):
    def __init__(self, message, *, failure_kind=None, status_code=None, retry_at=None):
        super().__init__(message)
        self.failure_kind = failure_kind
        self.status_code = status_code
        self.retry_at = retry_at


_retry_catalogs = ContextVar('retry_failed_catalogs', default=False)


@contextmanager
def retry_failed_catalogs(enabled=True):
    """An explicit retry may refresh failed lookups, once per service per minute."""
    token = _retry_catalogs.set(enabled)
    try:
        yield
    finally:
        _retry_catalogs.reset(token)


def retry_requested(last_attempt):
    return _retry_catalogs.get() and time.time() - last_attempt >= 60


def archive_http_error(response, url):
    host = urlparse(url).hostname or 'Archive'
    provider = 'ExoFOP' if host == 'exofop.ipac.caltech.edu' else host
    status = response.status_code
    # Read only a bounded error prefix, never retain an HTML response as data.
    prefix = next(response.iter_content(8192), b'').lower()
    maintenance = status == 503 and b'maintenance' in prefix
    message = (f'{provider} is under maintenance.' if maintenance else
               f'{provider} is temporarily unavailable (HTTP {status}).' if status in {408, 429} or status >= 500 else
               f'{provider} request failed (HTTP {status}).')
    retry_at = None
    header = response.headers.get('Retry-After')
    if header:
        try:
            retry_at = time.time() + float(header) if header.isdigit() else parsedate_to_datetime(header).timestamp()
            retry_at = min(time.time() + 86400, max(time.time() + 60, retry_at))
        except (ValueError, TypeError, OverflowError):
            pass
    return ArchiveError(message, failure_kind='service' if status in {408, 429} or status >= 500 else 'http',
                        status_code=status, retry_at=retry_at)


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
        # Scientific JSON is authoritative; the rebuildable index serves hot reads.
        try:
            base = Path(os.environ.get('EXOPLANET_WORLD_WORK_ROOT', os.environ.get('EXORELAY_WORK_ROOT', '/work'))).absolute() / 'discovery'
            if path.absolute().is_relative_to(base):
                from .ledger import notify_json
                notify_json(path, data)
        except ImportError:
            pass
        except Exception:
            logging.exception('Discovery index update failed; restart reconciliation will repair it')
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
    if not _network.acquire(timeout=120):
        raise ArchiveError("The archive is busy. Try again shortly.")
    try:
        from .network import global_slot
        with global_slot():
            yield
    finally:
        _network.release()


def request_bytes(url: str, *, params=None, data=None, max_bytes=24 * 1024**2, timeout=35) -> bytes:
    # All callers supply fixed service origins; user-provided URLs are never fetched.
    with network_slot():
        for attempt in range(2):
            try:
                from .network import session
                with session().request("POST" if data else "GET", url, params=params, data=data,
                                      headers={"User-Agent": "ExoplanetWorld/1.0 (TESS research)"},
                                      timeout=(8, timeout), stream=True) as response:
                    if response.status_code >= 400:
                        failure = archive_http_error(response, url)
                        # Maintenance/rate limits have a shared catalog backoff;
                        # immediately repeating them cannot improve the result.
                        if attempt == 0 and response.status_code in {408, 500, 502, 504}:
                            time.sleep(.5)
                            continue
                        raise failure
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
                    host = urlparse(url).hostname or 'Archive'
                    raise ArchiveError(f'{host} could not be reached. Retry shortly.', failure_kind='service') from exc
                time.sleep(.5)
    raise ArchiveError("Archive unavailable.")


def cached_json(key: str, ttl: int, operation):
    from .network import file_lock
    with file_lock('cache:' + key):
        return _cached_json(key, ttl, operation)


def _cached_json(key: str, ttl: int, operation):
    cache = root() / "cache"
    cache.mkdir(exist_ok=True)
    path = cache / (hashlib.sha256(key.encode()).hexdigest() + ".json")
    try:
        stat = path.stat()
        if time.time() - stat.st_mtime < ttl:
            return _read_cached_json(str(path), stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        pass  # Another reader may have evicted a disposable entry.

    value = operation()
    trim_cache(reserve=len(json.dumps(value).encode('utf-8')))
    atomic_json(path, value)
    return value


@lru_cache(maxsize=48)
def _read_cached_json(path, modified, size):
    # Cached objects are shared read-only; consumers modifying rows must copy.
    return json.loads(Path(path).read_text())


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
        content = request_bytes(MAST, data={"request": json.dumps(query)})
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError) as exc:
            raise ArchiveError("MAST returned an unreadable catalog. Retry shortly.", failure_kind='service') from exc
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


def _cached_stars(cache, ids):
    details = {}
    for target in ids:
        try:
            saved = json.loads((cache / f'{target}.json').read_text())
            if (saved.get('schema') == 2 and 0 <= time.time() - saved['checked_at'] < 7 * 86400
                    and isinstance(saved['star'], dict)):
                details[target] = saved['star']
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return details


def star_details(ids: list[str]):
    if not ids:
        return {}
    ids = list(dict.fromkeys(tic_id(value) for value in ids))
    cache = root() / 'metadata' / 'stars'
    cache.mkdir(parents=True, exist_ok=True)
    details = _cached_stars(cache, ids)
    if len(details) == len(ids):
        return details
    from .network import file_lock
    try:
        # A survey batch and individual workers share both successful rows and
        # outage backoff. Recheck after locking: another process may have fetched
        # the missing stars while this caller waited.
        with file_lock('stellar-service:MAST-TIC'):
            details.update(_cached_stars(cache, [target for target in ids if target not in details]))
            missing = [target for target in ids if target not in details]
            if not missing:
                return details
            service = cache.parent / 'tic-service.json'
            try:
                saved = json.loads(service.read_text())
                waiting = (saved.get('status') == 'unavailable'
                           and 0 <= time.time() - saved['failed_at'] < 1800
                           and not retry_requested(saved['failed_at']))
            except (OSError, ValueError, KeyError, TypeError):
                waiting = False
            if waiting:
                raise ArchiveError('TIC stellar properties are temporarily unavailable; retry after the shared 30-minute backoff.')
            for start in range(0, len(missing), 100):
                group = missing[start:start + 100]
                try:
                    rows = mast("Mast.Catalogs.Filtered.Tic", {"columns": "*", "filters": [{"paramName": "ID", "values": group}]}, size=max(100, len(group)))["data"]
                    parsed = {tic_id(r["ID"]): {"tmag": number(r.get("Tmag")), "teff": number(r.get("Teff")), "radius": number(r.get("rad")),
                                "ra": number(r.get("ra")), "dec": number(r.get("dec")), "contamination": number(r.get("contratio")), "mass": number(r.get("mass")), "logg": number(r.get("logg")),
                                "metallicity": number(r.get("MH")), "radius_error": number(r.get("e_rad")), "mass_error": number(r.get("e_mass")), "teff_error": number(r.get("e_Teff")),
                                "gaia_id": str(r['GAIA']) if r.get('GAIA') else None, 'gaia_release': 'Gaia DR2',
                                'pmra': number(r.get('pmRA')), 'pmdec': number(r.get('pmDEC'))} for r in rows}
                except (ArchiveError, ValueError, KeyError, TypeError) as exc:
                    failed_at = time.time()
                    atomic_json(service, {'schema': 1, 'status': 'unavailable', 'failed_at': failed_at,
                                          'retry_at': failed_at + 1800})
                    raise ArchiveError('TIC stellar properties are temporarily unavailable. Retry shortly.') from exc
                for target, star in parsed.items():
                    if target in group:
                        atomic_json(cache / f'{target}.json', {'schema': 2, 'checked_at': time.time(), 'star': star, 'provider': 'MAST TIC'})
                        details[target] = star
                atomic_json(service, {'schema': 1, 'status': 'checked', 'checked_at': time.time()})
    except ArchiveError:
        if not details:
            raise
        # Missing rows remain missing; do not discard valid stars or create fresh
        # negative cache entries when the service or another batch failed.
    return details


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
    return select_manifest_products(rows, tic, sectors, source)


def product_identity(row):
    values = {key: row.get(key) for key in ('dataURL', 'obsid', 'sequence_number', 'provenance_name', 't_exptime', 'dataRelease', 'version', 'checksum')}
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def select_manifest_products(rows, tic, sectors, source='auto'):
    tic = tic_id(tic)
    by_sector = {}
    for row in rows:
        if not valid_light_curve(row) or tic_id(row["target_name"]) != tic:
            continue
        if source != 'auto' and row['provenance_name'] != source:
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
                    float(row.get("t_exptime") or 9999), -int(row.get("obsid") or 0))
        selected.append(sorted(rows, key=rank)[0])
    return selected


def manifest(sector, source='auto', page=1, size=500):
    payload = observations(sector=sector, source=source, page=page, size=size)
    products = [{**row, 'product_key': product_identity(row)} for row in payload['data'] if valid_light_curve(row)]
    return {**payload, 'data': products, 'checked_at': time.time(),
            'sha256': hashlib.sha256(json.dumps(products, sort_keys=True).encode()).hexdigest()}


def host_products(tic, source='auto'):
    rows, page = [], 1
    while True:
        payload = observations(tic, source=source, page=page, size=500)
        rows.extend(payload['data'])
        if page >= int(payload.get('paging', {}).get('pagesFiltered', 1)):
            break
        page += 1
        if page > 20:
            raise ArchiveError('Target product listing exceeds the bounded archive budget.')
    sectors = sorted({int(row['sequence_number']) for row in rows if valid_light_curve(row)})
    return select_manifest_products(rows, tic, sectors, source)


def observation_time(product):
    """MAST observation dates, not sector identifiers, determine recency.

    Special sector 1751 occurred during sector 99. Missing dates remain
    explicit; a sector number cannot establish where they fall in time.
    """
    for field in ('t_max', 't_min'):
        value = product.get(field)
        if isinstance(value, bool):
            continue
        try:
            value = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0:
            return value
    return None


def recent_products(products, limit):
    """Choose dated observations first; use sector order for undated ties.

    Return canonical sector order so manifests and transferred snapshots keep
    their existing ordering contract. No special observation is blacklisted.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError('Observation limit must be a positive integer.')
    def rank(product):
        observed = observation_time(product)
        return observed is not None, observed or 0., int(product['sequence_number'])
    selected = sorted(products, key=rank, reverse=True)[:limit]
    return sorted(selected, key=lambda product: int(product['sequence_number']))


def expand_products(requested, available, limit=8, *, extended=False):
    """Share the same expansion between native and browser computations."""
    chosen = {int(p['sequence_number']): p for p in recent_products(available, limit)}
    primary = set(chosen) | {int(p['sequence_number']) for p in requested}
    if extended:
        if len(available) <= 12:
            chosen.update({int(p['sequence_number']): p for p in available})
        else:
            # Same selection as the frozen qualification: preserve recent data
            # and four early observations; requested inputs remain mandatory.
            older = [p for p in available if int(p['sequence_number']) not in chosen]
            older.sort(key=lambda p: (observation_time(p) is None, observation_time(p) or 0., int(p['sequence_number'])))
            chosen.update({int(p['sequence_number']): p for p in older[:4]})
    chosen.update({int(p['sequence_number']): p for p in requested})
    return [chosen[sector] for sector in sorted(chosen)], {
        'expanded': True,
        'available_sectors': [int(p['sequence_number']) for p in available],
        'omitted_sectors': [int(p['sequence_number']) for p in available if int(p['sequence_number']) not in chosen],
        'selection_order': 'Observation end time (t_max, falling back to t_min); dated observations first; sector number breaks ties',
        'undated_sectors': [int(p['sequence_number']) for p in available if observation_time(p) is None],
        **({'extended_search': True, 'standard_sectors': sorted(primary),
            'policy': 'Recent eight plus earliest four additional sectors, or all when at most twelve; requested sectors retained.'} if extended else {}),
    }


def host_products_snapshot(tic, source='auto', *, include_stars=False):
    """Transfer the same complete host listing through an authenticated assignment.

    The archive's ordinary one-hour response cache remains authoritative. This
    timestamp records when the server resolved that listing, not FITS retrieval.
    """
    target = tic_id(tic)
    if source not in (*SOURCES, 'auto'):
        raise ValueError('Unsupported discovery archive source.')
    snapshot = {'schema': 1, 'kind': 'mast-host-products', 'tic': target, 'source': source,
                'origin': MAST, 'resolved_at': time.time(), 'cache_ttl_seconds': 3600,
                'products': host_products(target, source)}
    if include_stars:
        try:
            star = star_details([target]).get(target)
            saved = json.loads((root() / 'metadata' / 'stars' / f'{target}.json').read_text())
            if star and saved.get('schema') == 2 and saved.get('star') == star:
                snapshot['stellar'] = {'provider': 'MAST TIC', 'checked_at': saved['checked_at'], 'star': star}
        except (ArchiveError, OSError, ValueError, KeyError, TypeError):
            pass  # Missing stellar metadata retains the ordinary local lookup.
    snapshot['sha256'] = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(',', ':'),
                                                  allow_nan=False).encode()).hexdigest()
    return snapshot


def snapshot_host_products(snapshot, tic, source='auto'):
    """Validate transferred metadata; invalid/stale inputs use the normal lookup."""
    if not isinstance(snapshot, dict):
        return None
    try:
        payload = {key: value for key, value in snapshot.items() if key != 'sha256'}
        encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        resolved = snapshot['resolved_at']
        if (len(encoded) > 1024 ** 2 or snapshot.get('schema') != 1
                or snapshot.get('kind') != 'mast-host-products' or snapshot.get('origin') != MAST
                or snapshot.get('tic') != tic_id(tic) or snapshot.get('source') != source
                or snapshot.get('cache_ttl_seconds') != 3600
                or not isinstance(resolved, (int, float)) or isinstance(resolved, bool)
                or not -60 <= time.time() - resolved <= 3600
                or hashlib.sha256(encoded).hexdigest() != snapshot.get('sha256')):
            return None
        products = snapshot['products']
        if not isinstance(products, list) or len(products) > 10000:
            return None
        sectors = []
        for product in products:
            if (not isinstance(product, dict) or not valid_light_curve(product)
                    or tic_id(product['target_name']) != tic_id(tic)
                    or (source != 'auto' and product['provenance_name'] != source)
                    or isinstance(product['sequence_number'], bool)):
                return None
            sector = int(product['sequence_number'])
            if sector < 1 or sector != float(product['sequence_number']):
                return None
            sectors.append(sector)
        if sectors != sorted(set(sectors)):
            return None
        return products
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def snapshot_star_details(snapshot, tic, source='auto'):
    """Use only the original, still-current TIC cache entry inside the snapshot."""
    if snapshot_host_products(snapshot, tic, source) is None:
        return None
    stellar = snapshot.get('stellar')
    if not isinstance(stellar, dict) or stellar.get('provider') != 'MAST TIC':
        return None
    checked = stellar.get('checked_at')
    star = stellar.get('star')
    if (not isinstance(checked, (int, float)) or isinstance(checked, bool)
            or not -60 <= time.time() - checked < 7 * 86400
            or not isinstance(star, dict) or not star):
        return None
    numeric = {'tmag', 'teff', 'radius', 'ra', 'dec', 'contamination', 'mass', 'logg',
               'metallicity', 'radius_error', 'mass_error', 'teff_error', 'pmra', 'pmdec'}
    if any(value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)))
           for key, value in star.items() if key in numeric):
        return None
    return star


def download_product(product: dict):
    from .network import file_lock
    with file_lock('download:' + product_identity(product)):
        return _download_product(product)


def _download_product(product: dict):
    if not valid_light_curve(product):
        raise ArchiveError("This is not a supported TESS light-curve product.")
    uri = product["dataURL"]
    trim_cache()
    path = root() / "cache" / (product_identity(product) + ".fits")
    if not path.exists():
        from .network import public_cloud_url
        cloud = public_cloud_url(uri)
        try:
            content = request_bytes(cloud, max_bytes=32 * 1024**2, timeout=60) if cloud else request_bytes(DOWNLOAD, params={"uri": uri}, max_bytes=32 * 1024**2, timeout=60)
        except ArchiveError:
            if not cloud:
                raise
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


@lru_cache(maxsize=4)
def _prefetch_pool(pid, workers):
    """Keep download threads and their pooled HTTP sessions alive across jobs."""
    from concurrent.futures import ThreadPoolExecutor
    return ThreadPoolExecutor(max_workers=workers, thread_name_prefix='discovery-download')


def prefetch_products(products, workers=2):
    """Bounded concurrent I/O; host-wide locks deduplicate and limit requests."""
    from concurrent.futures import wait
    pool = _prefetch_pool(os.getpid(), max(1, min(4, workers)))
    futures = [pool.submit(download_product, product) for product in products]
    try:
        return [future.result() for future in futures]
    finally:
        # A failed download cannot leave background work attributed to the next
        # job in a persistent process. Running requests have bounded timeouts.
        for future in futures:
            future.cancel()
        wait(futures)


def catalog_snapshot(key, load):
    """Share successful snapshots and outage backoff between search processes.

    A stale snapshot can identify a known object, but cannot establish absence.
    """
    from .network import file_lock
    with file_lock('catalog:' + key):
        return _catalog_snapshot(key, load)


def _catalog_snapshot(key, load):
    cache = root() / "cache"
    cache.mkdir(exist_ok=True)
    path = cache / (hashlib.sha256(("catalog-v2:" + key).encode()).hexdigest() + ".json")
    try:
        stat = path.stat()
        saved = _read_cached_json(str(path), stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        saved = {}
    now = time.time()
    last_attempt = saved.get('attempted_at', saved.get('retry_at', 3600) - 3600)
    force_retry = (saved.get('status') != 'checked' and retry_requested(last_attempt)
                   and now >= saved.get('provider_retry_at', 0))
    if saved.get("retry_at", 0) > now and not force_retry:
        return saved
    if saved.get("status") == "checked" and now - saved.get("checked_at", 0) < 21600:
        return preserve_catalog(saved)
    try:
        value = preserve_catalog({**load(), "status": "checked", "checked_at": now})
    except (ArchiveError, UnicodeError, csv.Error, ValueError, KeyError, TypeError) as exc:
        logging.warning("Discovery catalog %s unavailable: %s", key, exc)
        failures = saved.get('failures', 0) + 1
        delay = min(21600, 3600 * 2 ** min(failures - 1, 3))
        value = {**saved, "status": "stale" if saved.get("rows") else "unavailable",
                 "rows": saved.get("rows", []), "retry_at": max(now + delay, getattr(exc, 'retry_at', None) or 0),
                 "error": str(exc), 'attempted_at': now, 'failures': failures,
                 'failure_kind': getattr(exc, 'failure_kind', None) or 'input',
                 'http_status': getattr(exc, 'status_code', None),
                 'provider_retry_at': getattr(exc, 'retry_at', None) or 0}
    trim_cache(reserve=len(json.dumps(value).encode()))
    atomic_json(path, value)
    return value


def preserve_catalog(snapshot):
    """Retain the exact normalized lookup, including evidence for catalog absence."""
    if snapshot.get('snapshot_sha256'):
        return snapshot
    payload = {key: value for key, value in snapshot.items() if key not in {'checked_at', 'status', 'retry_at', 'error'}}
    content = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    digest = hashlib.sha256(content).hexdigest()
    path = root() / 'artifacts' / 'catalog' / f'{digest}.json'
    if not path.exists():
        atomic_json(path, json.loads(content))
    return {**snapshot, 'snapshot_sha256': digest}


def parse_exofop(content, kind):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    reader.fieldnames = [name.strip() for name in (reader.fieldnames or [])]
    if not {"TIC ID", "Period (days)", kind}.issubset(reader.fieldnames):
        raise ArchiveError("ExoFOP returned an unexpected catalog format.")
    rows = [{"tic": tic_id(r["TIC ID"]), "name": f"{kind} {r[kind].strip()}",
             "period": number(r.get("Period (days)")),
             "epoch": number(r.get("Epoch (BJD)") or r.get("Transit Epoch (BJD)")),
             "period_error_days": number(r.get("Period (days) Error")),
             "epoch_error_days": number(r.get("Epoch (BJD) Error")),
             "duration_hours": number(r.get("Duration (hours)")),
             'ra': number(r.get('RA')), 'dec': number(r.get('Dec')),
             'time_reference': 'BJD',
             "disposition": r.get("TFOPWG Disposition") or r.get("User Disposition") or r.get("TESS Disposition")}
            for r in reader]
    if not rows:
        raise ArchiveError("ExoFOP returned an empty catalog.")
    return rows


def nasa_toi_catalog():
    url = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
    def load():
        query = "select tid,toi,ra,dec,pl_orbper,pl_orbpererr1,pl_tranmid,pl_tranmiderr1,pl_trandurh,tfopwg_disp from toi"
        rows = json.loads(request_bytes(url, params={"query": query, "format": "json"}))
        if not isinstance(rows, list) or not rows:
            raise ArchiveError("NASA returned an unexpected TOI catalog.")
        return {"rows": [{"tic": tic_id(r["tid"]), "name": f"TOI {r['toi']}",
                          "period": number(r["pl_orbper"]), "epoch": number(r["pl_tranmid"]),
                          "period_error_days": number(r.get("pl_orbpererr1")), "epoch_error_days": number(r.get("pl_tranmiderr1")),
                          "duration_hours": number(r.get("pl_trandurh")),
                          'ra': number(r.get('ra')), 'dec': number(r.get('dec')), 'time_reference': 'BJD',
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
    data = confirmed_catalog()
    signals.extend(r for r in data['rows'] if r['tic'] == tic)
    checks.append({'source': 'Confirmed', **{key: value for key, value in data.items() if key != 'rows'}})
    from .novelty import published_signals
    published, coverage = published_signals(tic)
    signals.extend(published)
    checks.extend(coverage)
    if sectors:
        tces, check = tce_signals(tic, sectors)
        signals.extend(tces)
        checks.append(check)
    return {"signals": signals, "checks": checks, "lookup_version": 3, "exofop_url": f"https://exofop.ipac.caltech.edu/tess/target.php?id={tic}",
            "tce_url": "https://archive.stsci.edu/tess/bulk_downloads/bulk_downloads_tce.html"}


def confirmed_catalog():
    """One versioned survey-wide snapshot, instead of one TAP call per star."""
    url = 'https://exoplanetarchive.ipac.caltech.edu/TAP/sync'
    def load():
        query = 'select tic_id,pl_name,ra,dec,pl_orbper,pl_orbpererr1,pl_tranmid,pl_tranmiderr1,pl_tranmid_systemref,pl_trandur from pscomppars where tic_id is not null'
        content = request_bytes(url, params={'query': query, 'format': 'json'})
        rows = json.loads(content)
        if not isinstance(rows, list) or not rows:
            raise ArchiveError('Unexpected planet catalog response')
        return {'rows': [{'tic': tic_id(row['tic_id']), 'source': 'Confirmed', 'name': row['pl_name'],
                          'period': number(row.get('pl_orbper')), 'epoch': number(row.get('pl_tranmid')),
                          'period_error_days': number(row.get('pl_orbpererr1')), 'epoch_error_days': number(row.get('pl_tranmiderr1')),
                          'time_reference': row.get('pl_tranmid_systemref'), 'ra': number(row.get('ra')), 'dec': number(row.get('dec')),
                          'duration_hours': number(row.get('pl_trandur')), 'disposition': 'Confirmed'} for row in rows],
                'url': 'https://exoplanetarchive.ipac.caltech.edu/', 'provider': 'NASA Exoplanet Archive',
                'sha256': hashlib.sha256(content).hexdigest()}
    return catalog_snapshot('confirmed-all-v3', load)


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
        signals, raw_hashes = [], {}
        selected = sorted(products)[:8]
        for uri in selected:
            content = request_bytes(DOWNLOAD, params={"uri": uri}, max_bytes=8 * 1024**2)
            signals.extend({**r, "uri": uri} for r in parse_tce_xml(content, tic))
            digest = hashlib.sha256(content).hexdigest()
            raw = root() / 'artifacts' / 'catalog-raw' / digest
            raw.parent.mkdir(parents=True, exist_ok=True)
            if not raw.exists():
                fd, temporary = tempfile.mkstemp(dir=raw.parent, prefix='.tce-')
                try:
                    with os.fdopen(fd, 'wb') as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, raw)
                finally:
                    Path(temporary).unlink(missing_ok=True)
            from .ledger import track_file
            track_file(raw)
            raw_hashes[uri] = digest
        return {'rows': signals, 'reports': len(selected), 'discovered_reports': len(products),
                'omitted_reports': sorted(set(products) - set(selected)), 'file_sha256': raw_hashes,
                'url': url, 'provider': 'MAST', 'sectors': sorted(set(sectors)),
                'scope': 'MAST-indexed SPOC / TESS-SPOC DV XML for requested sectors; at most eight reports'}
    result = catalog_snapshot('tce-v3:' + tic + ':' + ','.join(map(str, sorted(set(sectors)))), load)
    check = {'source': 'TCE (selected sectors)', 'url': url, **{k: v for k, v in result.items() if k != 'rows'}}
    if check.get('status') == 'checked' and check.get('omitted_reports'):
        check['status'] = 'incomplete'
    return result['rows'], check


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
