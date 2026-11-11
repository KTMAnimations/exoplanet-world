"""A saved copy of NASA's Planetary Systems table for reductions during NASA outages.

The worker downloads the transiting rows of NASA's PS table once a day while
NASA answers. A reduction reads it only after NASA's catalog service and table
download have both failed. EXOTIC's queries keep the exact filters used for
NASA's own table download, and the reduction log names the date of the copy.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from io import StringIO
from pathlib import Path
import tempfile
import time

VERSION = 1
ARCHIVE = "https://exoplanetarchive.ipac.caltech.edu"
# Reductions request this address; the server host answers it from disk and the
# browser transport from its own site. It is never fetched from the internet.
SAVED_URL = "https://exoplanet.world/api/nasa-ps"
SOURCE = "NASA Exoplanet Archive Planetary Systems table (PS; DOI 10.26133/NEA12)"
REFRESH_SECONDS = 24 * 3600
RETRY_SECONDS = 3600
MAX_AGE_SECONDS = 30 * 24 * 3600
MAX_BYTES = 96 * 1024**2
MIN_ROWS = 1000
# Every column EXOTIC 4.3.1 requests from PS, plus the flags its filters use.
COLUMNS = tuple(sorted((
    "pl_name,hostname,tran_flag,default_flag,pl_massj,pl_radj,pl_radjerr1,pl_radjerr2,"
    "pl_ratdor,pl_ratdorerr1,pl_ratdorerr2,pl_orbincl,pl_orbinclerr1,pl_orbinclerr2,"
    "pl_orbper,pl_orbpererr1,pl_orbpererr2,pl_orbeccen,pl_orblper,pl_tranmid,"
    "pl_tranmiderr1,pl_tranmiderr2,pl_trandep,pl_trandeperr1,pl_trandeperr2,"
    "pl_ratror,pl_ratrorerr1,pl_ratrorerr2,st_teff,st_tefferr1,st_tefferr2,"
    "st_met,st_meterr1,st_meterr2,sy_pmra,sy_pmdec,sy_dist,st_logg,st_loggerr1,"
    "st_loggerr2,st_mass,st_rad,st_raderr1,st_raderr2,ra,dec,pl_pubdate"
).split(",")))


def folder(work_root: str | Path | None = None) -> Path:
    root = work_root or os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work"))
    return Path(root) / "nasa-ps"


def valid_table(table) -> bool:
    return (set(COLUMNS).issubset(table.columns) and len(table) >= MIN_ROWS
            and not table.pl_name.isna().any()
            and all(isinstance(name, str) and name.strip() for name in table.pl_name)
            and table.tran_flag.isin([1]).all() and table.default_flag.isin([0, 1]).all())


def _metadata(path: Path):
    try:
        if path.is_symlink() or path.stat().st_size > 64 * 1024:
            return None
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    retrieved = saved.get("retrieved_at") if isinstance(saved, dict) else None
    if (saved is None or saved.get("version") != VERSION or saved.get("source") != SOURCE
            or type(retrieved) not in (int, float) or not math.isfinite(retrieved)
            or not isinstance(saved.get("sha256"), str) or saved.get("file") != f"ps-{saved['sha256'][:16]}.csv"):
        return None
    return saved


def due(directory: Path, now: float | None = None) -> bool:
    saved = _metadata(directory / "ps.json")
    return saved is None or not 0 <= (now or time.time()) - saved["retrieved_at"] < REFRESH_SECONDS


def _write(path: Path, data: bytes) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def refresh(directory: Path) -> bool:
    """Save NASA's current table; keep the previous copy on any failure."""
    import pandas
    import requests
    query = f"select {','.join(COLUMNS)} from ps where tran_flag = 1"
    try:
        with requests.get(ARCHIVE + "/TAP/sync", params={"query": query, "format": "csv"},
                          timeout=(10, 180), stream=True) as response:
            response.raise_for_status()
            chunks, size = [], 0
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                size += len(chunk)
                if size > MAX_BYTES:
                    return False
                chunks.append(chunk)
        content = b"".join(chunks)
        if not valid_table(pandas.read_csv(StringIO(content.decode("utf-8-sig")))):
            return False
    except (requests.RequestException, ValueError, UnicodeError, pandas.errors.ParserError, pandas.errors.EmptyDataError):
        return False
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(content).hexdigest()
    previous = _metadata(directory / "ps.json")
    # Each copy has its own name, so a reader never pairs one copy's bytes
    # with another's checksum. The previous copy stays for readers mid-request.
    name = f"ps-{digest[:16]}.csv"
    _write(directory / name, content)
    _write(directory / "ps.json", json.dumps({"version": VERSION, "source": SOURCE, "query": query,
                                              "retrieved_at": time.time(), "sha256": digest, "file": name}).encode())
    keep = {name, previous and previous["file"]}
    for stale in directory.glob("ps-*.csv"):
        if stale.name not in keep:
            stale.unlink(missing_ok=True)
    return True


def saved(directory: Path, now: float | None = None):
    """The saved CSV path and its metadata, when no older than MAX_AGE_SECONDS."""
    metadata = _metadata(directory / "ps.json")
    if metadata is None or not 0 <= (now or time.time()) - metadata["retrieved_at"] <= MAX_AGE_SECONDS:
        return None
    path = directory / metadata["file"]
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        return None
    return path, metadata


def maintain(directory: Path, stopping) -> None:
    """Refresh daily while the worker runs; retry hourly while NASA is down."""
    while not stopping.is_set():
        metadata = _metadata(directory / "ps.json")
        if due(directory):
            delay = REFRESH_SECONDS if refresh(directory) else RETRY_SECONDS
        else:
            delay = max(60, REFRESH_SECONDS - (time.time() - metadata["retrieved_at"]))
        stopping.wait(delay)
