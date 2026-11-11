"""Keep EXOTIC's selected NASA parameters for retries of the same observation."""
from datetime import datetime, timezone
from functools import wraps
import json
import math
import os
from pathlib import Path
import tempfile
import time


FRESH_SECONDS = 24 * 60 * 60
MAX_AGE_SECONDS = 30 * FRESH_SECONDS
MAX_BYTES = 64 * 1024
SOURCE = "NASA Exoplanet Archive"
SELECTION = "EXOTIC 4.3.1 _new_scrape"
COLUMNS = set((
    "pl_name,hostname,tran_flag,pl_massj,pl_radj,pl_radjerr1,pl_radjerr2,"
    "pl_ratdor,pl_ratdorerr1,pl_ratdorerr2,pl_orbincl,pl_orbinclerr1,pl_orbinclerr2,"
    "pl_orbper,pl_orbpererr1,pl_orbpererr2,pl_orbeccen,pl_orblper,pl_tranmid,"
    "pl_tranmiderr1,pl_tranmiderr2,pl_trandep,pl_trandeperr1,pl_trandeperr2,"
    "pl_ratror,pl_ratrorerr1,pl_ratrorerr2,st_teff,st_tefferr1,st_tefferr2,"
    "st_met,st_meterr1,st_meterr2,sy_pmra,sy_pmdec,sy_dist,st_logg,st_loggerr1,"
    "st_loggerr2,st_mass,st_rad,st_raderr1,st_raderr2,ra,dec,pl_pubdate"
).split(","))


def read_json(path):
    if path.is_symlink() or path.stat().st_size > MAX_BYTES:
        raise ValueError("Invalid parameter snapshot file")
    return json.loads(path.read_text())


def valid_rows(rows, identity):
    # eaConf is EXOTIC's final publication selection, including its normal
    # missing-column filling. It is not an original PS row or composite table.
    if not identity or not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return False
    row = rows[0]
    if (not COLUMNS.issubset(row) or row["pl_name"] != identity["planet_name"]
            or not isinstance(row["hostname"], str) or not row["hostname"].strip()
            or (identity.get("host_name") and row["hostname"] != identity["host_name"])
            or not isinstance(row["pl_pubdate"], str)):
        return False
    for key in COLUMNS - {"pl_name", "hostname", "pl_pubdate"}:
        value = row[key]
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
            return False
    if row["tran_flag"] != 1:
        return False
    for key in ("pl_orbper", "pl_tranmid", "pl_ratdor", "st_teff"):
        if row[key] is None or row[key] <= 0:
            return False
    return (row["ra"] is not None and 0 <= row["ra"] < 360
            and row["dec"] is not None and -90 <= row["dec"] <= 90
            and row["pl_orbincl"] is not None and 0 < row["pl_orbincl"] <= 180)


def atomic_json(path, value):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump(value, file, allow_nan=False)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_snapshot(root, filename, identity, now):
    path = root / "nasa-parameters.json"
    if path.exists() or path.is_symlink():
        saved = read_json(path)
        if (not isinstance(saved, dict) or saved.get("version") != 1
                or saved.get("source") != SOURCE or saved.get("selection") != SELECTION):
            return None
    else:
        # Existing jobs already have a private, EXOTIC-generated eaConf file.
        # Adopt only a complete selection matching this job's verified identity;
        # retain its original retrieval time, never the time of this retry.
        saved = {"version": 1, "source": SOURCE, "selection": SELECTION,
                 "retrieved_at": filename.stat().st_mtime, "rows": read_json(filename)}
    retrieved = saved.get("retrieved_at")
    if (type(retrieved) not in (int, float) or not math.isfinite(retrieved)
            or not 0 <= now - retrieved <= MAX_AGE_SECONDS
            or not valid_rows(saved.get("rows"), identity)):
        return None
    return saved


def cached_catalog_scrape(original, catalog_error, saved_identity):
    """Wrap the pinned selection boundary; leave _get_params and fitting intact."""
    if (getattr(original, "_exoplanet_world_cache", False) is True
            or getattr(original, "_exorelay_cache", False) is True):
        return original

    @wraps(original)
    def scrape(self, filename="eaConf.json"):
        root = os.environ.get("EXOPLANET_WORLD_JOB_ROOT", os.environ.get("EXORELAY_JOB_ROOT"))
        root = Path(root).resolve() if root else None
        path = Path(filename).absolute()
        # This cache belongs to one private job, never a user-supplied file.
        if root is None or path != root / "eaConf.json" or path.is_symlink():
            return original(self, filename=filename)
        snapshot = None
        try:
            snapshot = load_snapshot(root, path, saved_identity(self.planet), time.time())
        except (OSError, ValueError, TypeError, KeyError):
            pass

        def reuse():
            rows = snapshot["rows"]
            # Preserve an unchanged legacy file's mtime even if cache storage
            # fails. A retry must never make an old snapshot appear fresh.
            try:
                unchanged = read_json(path) == rows
            except (OSError, ValueError, TypeError):
                unchanged = False
            if not unchanged:
                atomic_json(path, rows)
            try:
                atomic_json(root / "nasa-parameters.json", snapshot)
            except OSError:
                pass
            self.planet = rows[0]["pl_name"]
            date = datetime.fromtimestamp(snapshot["retrieved_at"], timezone.utc).isoformat()
            print(f"Using this observation's saved NASA parameters from {date} (EXOTIC 4.3.1 selection).", flush=True)
            return self.planet, False

        if snapshot and time.time() - snapshot["retrieved_at"] <= FRESH_SECONDS:
            return reuse()
        try:
            result = original(self, filename=filename)
        except catalog_error:
            if snapshot:
                print("NASA is unavailable. Reusing the previously verified parameter selection.", flush=True)
                return reuse()
            raise
        if not result[1]:
            try:
                rows = read_json(path)
                if valid_rows(rows, saved_identity(self.planet)):
                    # A saved NASA table keeps its own retrieval time, so a retry
                    # asks NASA again instead of treating old rows as fresh.
                    retrieved = getattr(getattr(self, "_archive_download", None), "retrieved_at", None) or time.time()
                    atomic_json(root / "nasa-parameters.json", {
                        "version": 1, "source": SOURCE, "selection": SELECTION,
                        "retrieved_at": retrieved, "rows": rows})
            except (OSError, ValueError, TypeError, KeyError):
                pass  # Optional cache storage cannot fail a successful lookup.
        return result

    scrape._exoplanet_world_cache = True
    return scrape
