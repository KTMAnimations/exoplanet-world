"""Documented RSP TAP access with durable UWS jobs and verified local snapshots.

No token is written to an experiment, error, request URL or export. The caller
supplies a private cache directory. Completed queries are immutable by hash.
"""
from __future__ import annotations

from pathlib import Path
import os
import re
import time
import warnings

import requests
from astropy.table import Table

from .storage import atomic_json, digest, file_hash, now, read_json

TAP_URL = "https://data.lsst.cloud/api/tap"
EXAMPLE_OBJECT = "743582465276261182"
REQUIRED = {
    "Object": {"objectId", "coord_ra", "coord_dec"},
    "ForcedSource": {"objectId", "visit", "detector", "band", "psfFlux", "psfFluxErr"},
    "Visit": {"visit", "expMidptMJD", "expTime"},
}
# Discover availability from TAP_SCHEMA; missing flags are an explicit readiness
# failure, not silently treated as all-good photometry.
QUALITY = ("psfFlux_flag", "pixelFlags_bad", "pixelFlags_edge", "pixelFlags_saturated",
           "pixelFlags_cr", "pixelFlags_interpolatedCenter", "pixelFlags_suspectCenter",
           "pixelFlags_nodata", "invalidPsfFlag")
CRITICAL = {"psfFlux_flag", "pixelFlags_bad", "pixelFlags_edge", "pixelFlags_saturated",
            "pixelFlags_nodata", "invalidPsfFlag"}


class RubinError(ValueError):
    pass


class TimeoutSession(requests.Session):
    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", (15, 90))
        return super().request(method, url, **kwargs)


class RubinArchive:
    def __init__(self, cache: Path, token: str | None = None, *, service=None, checkpoint=lambda *_: None):
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.checkpoint = checkpoint
        self.session = TimeoutSession()
        token = token or os.environ.get("RSP_TOKEN", "")
        if service is None:
            if not token:
                raise RubinError("Set RSP_TOKEN with read:tap access before retrieving Rubin data")
            import pyvo
            self.session.headers["Authorization"] = f"Bearer {token}"
            service = pyvo.dal.TAPService(TAP_URL, session=self.session)
        self.service = service

    def query(self, query, *, maxrec=20000, timeout=900):
        import pyvo
        from pyvo.dal.exceptions import DALOverflowWarning

        key = digest({"endpoint": TAP_URL, "adql": query, "maxrec": maxrec})
        directory = self.cache / key
        record_path, table_path = directory / "query.json", directory / "rows.ecsv"
        record = read_json(record_path, {})
        if table_path.exists() and record.get("sha256") == file_hash(table_path):
            return Table.read(table_path, format="ascii.ecsv"), record
        if table_path.exists():
            raise RubinError("Cached Rubin rows failed their checksum; remove this query cache and retry")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.checkpoint("query", {"query_sha256": key})
        try:
            url = record.get("uws_url")
            if url:
                if not re.fullmatch(re.escape(TAP_URL) + r"/async/[A-Za-z0-9_-]+", url):
                    raise RubinError("Invalid cached Rubin job URL")
                job = pyvo.dal.AsyncTAPJob(url, session=self.session)
            else:
                job = self.service.submit_job(query, maxrec=maxrec)
                record = {"endpoint": TAP_URL, "query": query, "query_sha256": key,
                          "maxrec": maxrec, "uws_url": job.url, "created_at": now()}
                atomic_json(record_path, record)
            if job.phase == "PENDING":
                job.run()
            deadline = time.monotonic() + timeout
            while job.phase not in {"COMPLETED", "ERROR", "ABORTED"}:
                self.checkpoint("query", {"query_sha256": key, "phase": job.phase})
                if time.monotonic() >= deadline:
                    raise RubinError("Rubin query is still running; resume to reconnect to the saved job")
                time.sleep(2)
            if job.phase != "COMPLETED":
                # Provider messages can include request details. Keep only a safe
                # failure category; retry creates a fresh remote job.
                record["uws_url"] = None
                record["failure"] = "remote_query_failed"
                atomic_json(record_path, record)
                try:
                    job.delete()
                except Exception:
                    pass
                raise RubinError("Rubin rejected or aborted the query; check the schema and retry")
            with warnings.catch_warnings():
                warnings.simplefilter("error", DALOverflowWarning)
                result = job.fetch_result().to_table()
            if len(result) >= maxrec:
                raise RubinError("Rubin query reached its row limit; narrow the query or increase the declared limit")
            temporary = directory / ".rows.ecsv"
            result.write(temporary, format="ascii.ecsv", overwrite=True)
            os.chmod(temporary, 0o600)
            os.replace(temporary, table_path)
            record.update(sha256=file_hash(table_path), rows=len(result), retrieved_at=now(), uws_url=None)
            atomic_json(record_path, record)
            try:
                job.delete()
            except Exception:
                pass
            return result, record
        except RubinError:
            raise
        except DALOverflowWarning:
            raise RubinError("Rubin truncated the query; no partial light curve was accepted") from None
        except Exception as exc:
            status = getattr(exc, "code", None) or getattr(getattr(exc, "response", None), "status_code", None)
            if status == 404 and record.get("uws_url"):
                record["uws_url"] = None
                record["failure"] = "remote_job_expired"
                atomic_json(record_path, record)
                raise RubinError("The saved Rubin query expired on the service; resume to submit it again") from None
            if status in {401, 403}:
                raise RubinError("RSP authentication failed; check the token's read:tap scope and expiry") from None
            raise RubinError("Rubin TAP request failed; the saved query can be resumed after checking access") from None

    def schema(self):
        table, record = self.query(
            "SELECT table_name,column_name,datatype,unit,description FROM TAP_SCHEMA.columns "
            "WHERE table_name IN ('dp2.Object','dp2.ForcedSource','dp2.Visit')", maxrec=10000)
        columns = {}
        for row in table:
            columns.setdefault(str(row["table_name"]).split(".")[-1], {})[str(row["column_name"])] = {
                "datatype": str(row["datatype"]), "unit": str(row["unit"]), "description": str(row["description"])}
        for name, required in REQUIRED.items():
            missing = required - columns.get(name, {}).keys()
            if missing:
                raise RubinError(f"dp2.{name} schema is missing: {', '.join(sorted(missing))}")
        missing = CRITICAL - columns["ForcedSource"].keys()
        if missing:
            raise RubinError(f"ForcedSource quality flags need review: {', '.join(sorted(missing))}")
        # Refuse a silent release/time/unit change. TAI is specified by the DP2
        # Visit documentation, and is saved explicitly with every converted curve.
        for table_name, name, accepted in (("ForcedSource", "psfFlux", {"njy"}),
                                           ("ForcedSource", "psfFluxErr", {"njy"}),
                                           ("Object", "coord_ra", {"deg", "degree", "degrees"}),
                                           ("Object", "coord_dec", {"deg", "degree", "degrees"}),
                                           ("Visit", "expTime", {"s", "second", "seconds"}),
                                           ("Visit", "expMidptMJD", {"d", "day", "days"})):
            if columns[table_name][name]["unit"].lower() not in accepted:
                raise RubinError(f"Unexpected unit for {table_name}.{name}; review schema before continuing")
        if not re.search(r"\bTAI\b", columns["Visit"]["expMidptMJD"]["description"]):
            raise RubinError("Visit timestamp description no longer explicitly specifies TAI; review the release before conversion")
        return {"columns": columns, "query": record, "time_scale": "TAI", "flux_unit": "nJy"}

    def resolve(self, target, *, radius_arcsec=2):
        if target.object_id:
            where = f"objectId={target.object_id}"
        else:
            where = ("CONTAINS(POINT('ICRS',coord_ra,coord_dec),CIRCLE('ICRS',"
                     f"{target.ra:.12f},{target.dec:.12f},{radius_arcsec / 3600:.12f}))=1")
        rows, record = self.query(f"SELECT objectId,coord_ra,coord_dec FROM dp2.Object WHERE {where}", maxrec=100)
        if len(rows) != 1:
            raise RubinError("No unique Rubin source: crossmatch is missing or ambiguous; resolve before searching")
        row = rows[0]
        return {"object_id": str(int(row["objectId"])), "ra": float(row["coord_ra"]), "dec": float(row["coord_dec"]),
                "crossmatch": record, "radius_arcsec": radius_arcsec if not target.object_id else None}

    def lightcurve(self, source, schema, *, maxrec=20000):
        flags = [name for name in QUALITY if name in schema["columns"]["ForcedSource"]]
        optional = [name for name in ("psfDiffFlux", "psfDiffFluxErr") if name in schema["columns"]["ForcedSource"]]
        fields = ["fs.objectId", "fs.visit", "fs.detector", "fs.band", "fs.psfFlux", "fs.psfFluxErr",
                  "v.expMidptMJD", "v.expTime", *[f"fs.{name}" for name in [*flags, *optional]]]
        query = (f"SELECT {','.join(fields)} FROM dp2.ForcedSource AS fs JOIN dp2.Visit AS v ON fs.visit=v.visit "
                 f"WHERE fs.objectId={source['object_id']} ORDER BY v.expMidptMJD,fs.visit,fs.detector")
        rows, record = self.query(query, maxrec=maxrec)
        return rows, {"source": source, "schema_sha256": schema["query"]["sha256"], "query": record,
                      "quality_columns": flags, "missing_optional_quality": sorted(set(QUALITY) - set(flags)),
                      "release": "dp2", "native_time": "MJD TAI", "flux_unit": "nJy",
                      "documentation": "https://dp2.lsst.io/tutorials/notebook/201/notebook-201-03.html"}


def background_query(ra, dec, radius_deg, limit=50):
    """Deterministic roster, selected without looking at the measured light curves.

    Morphology/brightness filtering can be applied to a frozen catalogue later;
    do not assume undocumented DP2 stellar classifiers or a universal bright cut.
    """
    if not (0 <= ra < 360 and -90 <= dec <= 90 and 0 < radius_deg <= 2 and 1 <= limit <= 500):
        raise RubinError("Invalid bounded field selection")
    return (f"SELECT TOP {int(limit)} objectId,coord_ra,coord_dec FROM dp2.Object WHERE "
            f"CONTAINS(POINT('ICRS',coord_ra,coord_dec),CIRCLE('ICRS',{ra:.12f},{dec:.12f},{radius_deg:.12f}))=1 "
            "ORDER BY objectId")
