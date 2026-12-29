"""Bounded, public, position-only queries and replayable catalog snapshots."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import erfa
import requests

_NASA = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
_ESA = "https://gea.esac.esa.int/tap-server/tap/sync"
_ESO = "https://archive.eso.org/tap_cat/sync"
_VIZIER = "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv"
_GAIA_DOC = (
    "https://gea.esac.esa.int/archive/documentation/GDR4/Gaia_archive/chap_datamodel/"
)
_NASA_DOC = "https://exoplanetarchive.ipac.caltech.edu/docs/"
REFERENCES = {
    "NASA PS": _NASA_DOC + "API_PS_columns.html",
    "NASA TOI": _NASA_DOC + "API_TOI_columns.html",
    "NASA K2": _NASA_DOC + "API_k2pandc_columns.html",
    "NASA ML": _NASA_DOC + "API_ML.html",
    "Gaia DR4": _GAIA_DOC + "sec_dm_main_source_catalogue/ssec_dm_gaia_source.html",
    "Gaia DR3": "https://doi.org/10.26093/cds/vizier.1355",
    "ESO VIRAC2": "https://www.eso.org/qi/catalog/show/424",
}
GAIA_TABLES = [
    _GAIA_DOC + "sec_dm_variability/ssec_dm_vari_" + name + ".html"
    for name in ("eclipsing_binary", "planetary_transit", "microlensing")
] + [
    _GAIA_DOC + "sec_dm_performance_verification/ssec_dm_gaia_exoplanet_candidates.html"
]

_LIMIT = 256
_MAX_RESPONSE = 2 * 1024 * 1024
_SCHEMA = "roman-public-catalog-v1"
# Linear rate relation between TCB and TDB, IAU 2006 Resolution B3.
_DAY_RATE = 1.0 - erfa.ELB

_COMMON = (
    "ra,dec,pl_orbper,pl_orbpererr1,pl_orbpererr2,pl_orbperlim,"
    "pl_tranmid,pl_tranmiderr1,pl_tranmiderr2,pl_tranmidlim,pl_trandep"
)
_NASA_TABLES = {
    "NASA PS": (
        "ps",
        _COMMON + ",pl_name,hostname,discoverymethod,pl_tsystemref,pl_trandur,"
        "gaia_dr3_id,gaia_dr4_id,st_rad,st_logg,pl_refname,pl_controv_flag,soltype,rowupdate",
    ),
    "NASA TOI": ("toi", _COMMON + ",toi,tid,tfopwg_disp,pl_trandurh"),
    "NASA K2": (
        "k2pandc",
        _COMMON + ",pl_name,hostname,disposition,pl_tsystemref,pl_trandur,pl_refname",
    ),
    "NASA ML": (
        "ml",
        "ra,dec,pl_name,ml_tsepmin,ml_tsepminerr1,ml_tsepminerr2,ml_tsepminlim,ml_xtimeein",
    ),
}
_DR4_COLUMNS = (
    "s.source_id,s.ra,s.dec,s.ref_epoch,s.ra_error,s.dec_error,s.pmra,s.pmdec,"
    "s.pmra_error,s.pmdec_error,s.parallax,s.parallax_error,s.phot_g_mean_mag,s.bp_rp,"
    "s.phot_variable_flag,s.phot_variable_best_class,s.ruwe,"
    "s.ipd_frac_multi_peak,s.rv_assumed_sb2,s.fraction_double_lined,"
    "b.reference_time,b.frequency,b.frequency_error,"
    "b.derived_primary_ecl_phase,b.derived_primary_ecl_phase_error,"
    "b.derived_primary_ecl_duration,b.derived_primary_ecl_depth,"
    "b.derived_secondary_ecl_phase,b.derived_secondary_ecl_phase_error,"
    "b.derived_secondary_ecl_duration,b.derived_secondary_ecl_depth,"
    "p.gaia_candidate_id,p.gaia_confirmed_id,p.known_system,p.solution_type,"
    "t.transit_reference_time,t.transit_period,t.transit_duration,t.transit_depth,"
    "m.paczynski1_tmax,m.paczynski1_tmax_error,m.paczynski1_te"
)
_DR4_TABLES = (
    "gaiadr4.gaia_source AS s "
    "LEFT OUTER JOIN gaiadr4.vari_eclipsing_binary AS b ON b.source_id=s.source_id "
    "LEFT OUTER JOIN gaiadr4.gaia_exoplanet_candidates AS p ON p.source_id=s.source_id "
    "LEFT OUTER JOIN gaiadr4.vari_planetary_transit AS t ON t.source_id=s.source_id "
    "LEFT OUTER JOIN gaiadr4.vari_microlensing AS m ON m.source_id=s.source_id"
)
_DR3_COLUMNS = "Source,RA_ICRS,DE_ICRS,e_RA_ICRS,e_DE_ICRS,pmRA,pmDE,e_pmRA,e_pmDE,Plx,e_Plx,Gmag,BP-RP,VarFlag,RUWE"
_DR3_KEYS = "source_id,ra,dec,ra_error,dec_error,pmra,pmdec,pmra_error,pmdec_error,parallax,parallax_error,phot_g_mean_mag,bp_rp,phot_variable_flag,ruwe"
_VIRAC_COLUMNS = (
    "sourceid,ra,de,ref_epoch,ra_error,de_error,pmra,pmde,pmra_error,pmde_error,"
    "parallax,parallax_error,phot_j_mean_mag,phot_h_mean_mag,phot_ks_mean_mag,"
    "phot_ks_std_mag,phot_ks_n_epochs,duplicate,uwe"
)


@dataclass(frozen=True)
class Query:
    catalog: str
    endpoint: str
    params: dict
    columns: str
    reference: str | None = None
    row_limit: int = _LIMIT
    parser: Callable[[bytes], tuple[list[dict], int]] | None = None

    @property
    def identity(self) -> dict:
        return {
            "schema": _SCHEMA,
            "catalog": self.catalog,
            "endpoint": self.endpoint,
            "query": self.params,
            "reference": self.reference or REFERENCES[self.catalog],
        }


def build_query(catalog: str, ra: float, dec: float) -> Query:
    """Fixed tables, columns and cone. The only external inputs are two finite numbers."""
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("Invalid sky position")
    x, y = f"{round(ra, 8) % 360:.8f}", f"{dec:.8f}"
    if catalog == "Gaia DR3":
        params = {
            "-source": "I/355/gaiadr3",
            "-c": f"{x} {y}",
            "-c.rs": 15,
            "-out": _DR3_COLUMNS,
            "-out.max": _LIMIT + 1,
        }
        return Query(catalog, _VIZIER, params, _DR3_COLUMNS)
    if catalog == "Gaia DR4":
        table, columns, endpoint = _DR4_TABLES, _DR4_COLUMNS, _ESA
        where = f"1=CONTAINS(POINT('ICRS',s.ra,s.dec),CIRCLE('ICRS',{x},{y},{15 / 3600:.10f}))"
    elif catalog == "ESO VIRAC2":
        table, columns, endpoint = "safcat.VVVX_VIRAC_V2_SOURCES", _VIRAC_COLUMNS, _ESO
        where = (
            f"duplicate=0 AND 1=CONTAINS(POINT('ICRS',ra,de),"
            f"CIRCLE('ICRS',{x},{y},{10 / 3600:.10f}))"
        )
    else:
        table, columns = _NASA_TABLES[catalog]
        endpoint = _NASA
        where = "default_flag=1 AND " if table in ("ps", "k2pandc") else ""
        # The TOI and ML TAP tables lack the HTM20 index required by CONTAINS.
        # Enclose the cone, wrap RA at the seam, then use spherical distances locally.
        radius = 30 / 3600 + 1e-8
        low, high = max(-90, dec - radius), min(90, dec + radius)
        where += f"dec BETWEEN {low:.8f} AND {high:.8f}"
        if low > -90 and high < 90:
            delta = radius / math.cos(math.radians(abs(dec) + radius))
            if delta < 180:
                left, right = (ra - delta) % 360, (ra + delta) % 360
                op = "AND" if left < right else "OR"
                where += f" AND (ra >= {left:.8f} {op} ra <= {right:.8f})"
    query = f"SELECT TOP {_LIMIT + 1} {columns} FROM {table} WHERE {where}"
    params = {"query": query, "format": "csv", "lang": "ADQL", "request": "doQuery"}
    return Query(catalog, endpoint, params, columns)


def number(value) -> float | None:
    """Reject malformed or infinite measurements, preserve unavailable values as null."""
    if value is None or (
        isinstance(value, str) and value.strip().lower() in ("", "null", "nan")
    ):
        return None
    if isinstance(value, bool):
        raise ValueError("Expected a number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Nonfinite catalog value")
    return result


def _scale(value, factor: float) -> float | None:
    result = number(value)
    return result * factor if result is not None else None


def _measurement(row: dict, key: str) -> tuple[float | None, float | None]:
    # A limit is not an ephemeris. Use the larger side of asymmetric errors.
    if number(row.get(key + "lim")):
        return None, None
    value = number(row.get(key))
    errors = [number(row.get(key + suffix)) for suffix in ("err1", "err2")]
    return value, max((abs(err) for err in errors if err is not None), default=None)


def _nasa(row: dict, catalog: str) -> dict:
    result = {
        "ra_deg": number(row["ra"]),
        "dec_deg": number(row["dec"]),
        "name": row.get("pl_name"),
    }
    if catalog == "NASA ML":
        epoch, error = _measurement(row, "ml_tsepmin")
        # The archive gives days without a guaranteed time scale or reference frame.
        return dict(
            result,
            classification="microlensing",
            epoch=epoch,
            epoch_err_days=error,
            time_system="UNSPECIFIED",
            t_e_days=number(row["ml_xtimeein"]),
        )
    period, period_error = _measurement(row, "pl_orbper")
    epoch, epoch_error = _measurement(row, "pl_tranmid")
    toi = catalog == "NASA TOI"
    if toi:
        result.update(name="TOI " + row["toi"], host_name="TIC " + row["tid"])
        if row["tid"].isdigit():
            result["object_url"] = (
                "https://exofop.ipac.caltech.edu/tess/target.php?id=" + row["tid"]
            )
        disposition = row["tfopwg_disp"]
    else:
        result["host_name"] = row["hostname"]
        disposition = row.get("disposition", row.get("soltype"))
        # Keep the bibliographic identifier from the PS reference, never raw HTML.
        citation = re.search(
            r"/abs/([A-Za-z0-9.+&_-]{10,40})/", row.get("pl_refname", "")
        )
        if citation:
            result["bibcode"] = citation[1]
            result["reference_url"] = (
                "https://ui.adsabs.harvard.edu/abs/" + quote(citation[1]) + "/abstract"
            )
    if catalog == "NASA PS":
        result["object_url"] = (
            "https://exoplanetarchive.ipac.caltech.edu/overview/"
            + quote(row["pl_name"], safe="")
        )
        result.update(
            method=row["discoverymethod"],
            gaia_dr3_id=row["gaia_dr3_id"],
            gaia_dr4_id=row["gaia_dr4_id"],
            radius_solar=number(row["st_rad"]),
            logg=number(row["st_logg"]),
            controversial=bool(number(row["pl_controv_flag"])),
            updated_on=row["rowupdate"],
        )
    classification = "planet" if catalog == "NASA PS" else "candidate"
    if disposition in ("FP", "FALSE POSITIVE"):
        classification = "false_positive"
    return dict(
        result,
        classification=classification,
        disposition=disposition,
        period_days=period if period and period > 0 else None,
        period_err_days=period_error,
        epoch=epoch,
        epoch_err_days=epoch_error,
        time_system="BJD" if toi else row["pl_tsystemref"].upper().replace("-", "_"),
        duration_hours=number(row["pl_trandurh" if toi else "pl_trandur"]),
        depth=_scale(row["pl_trandep"], 1e-6 if toi else 0.01),
    )


def _gaia_epoch(days: float | None) -> float | None:
    if days is None:
        return None
    a, b = erfa.tcbtdb(2455197.5, days)
    return float(a + b)


def _virac(row: dict) -> dict:
    if not row["sourceid"].isdigit():
        raise ValueError("Invalid VIRAC2 identifier")
    return dict(
        name="VIRAC2 " + row["sourceid"],
        classification="star",
        source_id=row["sourceid"],
        ra_deg=number(row["ra"]),
        dec_deg=number(row["de"]),
        ref_epoch=number(row["ref_epoch"]),
        pmra_masyr=number(row["pmra"]),
        pmdec_masyr=number(row["pmde"]),
        ra_error=number(row["ra_error"]),
        dec_error=number(row["de_error"]),
        pmra_error=number(row["pmra_error"]),
        pmdec_error=number(row["pmde_error"]),
        parallax_mas=number(row["parallax"]),
        parallax_error=number(row["parallax_error"]),
        j_mag=number(row["phot_j_mean_mag"]),
        h_mag=number(row["phot_h_mean_mag"]),
        ks_mag=number(row["phot_ks_mean_mag"]),
        ks_std_mag=number(row["phot_ks_std_mag"]),
        ks_epochs=number(row["phot_ks_n_epochs"]),
        uwe=number(row["uwe"]),
    )


def _gaia(row: dict, catalog: str):
    identifier = row["source_id"]
    if not identifier.isdigit():
        raise ValueError("Invalid Gaia identifier")
    name = f"{catalog} {identifier}"
    astrometry = dict(
        ra_deg=number(row["ra"]),
        dec_deg=number(row["dec"]),
        source_id=identifier,
        ref_epoch=number(row["ref_epoch"]) if catalog == "Gaia DR4" else 2016.0,
        pmra_masyr=number(row["pmra"]),
        pmdec_masyr=number(row["pmdec"]),
    )
    for key in ("ra", "dec", "pmra", "pmdec", "parallax"):
        astrometry[key + "_error"] = number(row[key + "_error"])
    yield dict(
        astrometry,
        name=name,
        classification="star",
        g_mag=number(row["phot_g_mean_mag"]),
        bp_rp=number(row["bp_rp"]),
        parallax_mas=number(row["parallax"]),
        ruwe=number(row["ruwe"]),
        variable_flag=row["phot_variable_flag"],
        variable_class=row.get("phot_variable_best_class"),
        multi_peak_percent=number(row.get("ipd_frac_multi_peak")),
        double_lined_fraction=number(row.get("fraction_double_lined")),
        suspected_sb2=(
            row["rv_assumed_sb2"].lower() in ("true", "1", "t")
            if row.get("rv_assumed_sb2")
            else None
        ),
    )
    if catalog == "Gaia DR3":
        return
    if row["gaia_candidate_id"] or row["gaia_confirmed_id"]:
        yield dict(
            astrometry,
            name=row["gaia_confirmed_id"] or row["gaia_candidate_id"],
            classification="candidate",
            host_name=name,
            method=row["solution_type"],
            disposition=row["known_system"],
            candidate_id=row["gaia_candidate_id"],
        )
    event = dict(astrometry, time_system="BJD_TDB", host_name=name)
    if number(row["transit_reference_time"]) is not None:
        mmag = number(row["transit_depth"])
        yield dict(
            event,
            name=name + " transit",
            classification="candidate",
            method="Transit",
            epoch=_gaia_epoch(number(row["transit_reference_time"])),
            period_days=_scale(row["transit_period"], _DAY_RATE),
            duration_hours=_scale(row["transit_duration"], 24 * _DAY_RATE),
            depth=1 - 10 ** (-0.0004 * mmag) if mmag is not None else None,
            band="G",
        )
    if number(row["paczynski1_tmax"]) is not None:
        yield dict(
            event,
            name=name + " microlensing",
            classification="microlensing",
            epoch=_gaia_epoch(number(row["paczynski1_tmax"])),
            epoch_err_days=_scale(row["paczynski1_tmax_error"], _DAY_RATE),
            t_e_days=_scale(row["paczynski1_te"], _DAY_RATE),
        )
    frequency = number(row["frequency"])
    if frequency and frequency > 0:
        period = _DAY_RATE / frequency
        for component in ("primary", "secondary"):
            base = f"derived_{component}_ecl_"
            phase, reference = (
                number(row[base + "phase"]),
                number(row["reference_time"]),
            )
            if component == "secondary" and phase is None:
                continue
            mid = (
                reference + phase / frequency
                if phase is not None and reference is not None
                else None
            )
            mag = number(row[base + "depth"])
            yield dict(
                event,
                name=f"{name} {component} eclipse",
                classification="eclipsing_binary",
                period_days=period,
                period_err_days=_scale(row["frequency_error"], period / frequency),
                epoch=_gaia_epoch(mid),
                epoch_err_days=_scale(row[base + "phase_error"], period),
                duration_hours=_scale(row[base + "duration"], 24 * period),
                band="G",
                depth=1 - 10 ** (-0.4 * mag) if mag is not None else None,
            )


def _parse(query: Query, data: bytes) -> tuple[list[dict], int]:
    content = data.decode("utf-8-sig")
    dr3 = query.catalog == "Gaia DR3"
    if dr3:
        if "#Name: I/355/gaiadr3" not in content or re.search(
            r"^#INFO\s+Error", content, re.I | re.M
        ):
            raise ValueError("VizieR returned an error or no table")
        content = "\n".join(
            line for line in content.splitlines() if line and not line.startswith("#")
        )
    reader = csv.reader(
        io.StringIO(content), delimiter="\t" if dr3 else ",", strict=True
    )
    columns = [key.split(".")[-1] for key in query.columns.split(",")]
    if [s.strip().lower() for s in next(reader, [])] != [s.lower() for s in columns]:
        raise ValueError("Unexpected catalog columns")
    if dr3:
        next(reader, None)  # units
        if not all(part.startswith("-") for part in next(reader, [""])):
            raise ValueError("Missing VizieR separator")
        columns = _DR3_KEYS.split(",")
    records = {}
    count = 0
    for values in reader:
        if not values:
            continue
        if len(values) != len(columns):
            raise ValueError("Truncated catalog response")
        count += 1
        if count > _LIMIT:
            break
        row = dict(zip(columns, (value.strip() for value in values)))
        if query.catalog.startswith("Gaia "):
            normalized = _gaia(row, query.catalog)
        elif query.catalog == "ESO VIRAC2":
            normalized = [_virac(row)]
        else:
            normalized = [_nasa(row, query.catalog)]
        for record in normalized:
            if (
                not record["name"]
                or record["ra_deg"] is None
                or record["dec_deg"] is None
                or not 0 <= record["ra_deg"] < 360
                or not -90 <= record["dec_deg"] <= 90
            ):
                raise ValueError("Invalid source identifier or sky position")
            # A multi-planet system can repeat one source and one eclipse in the left joins.
            clean = {k: v for k, v in record.items() if v is not None and v != ""}
            records[digest(clean)] = clean
    return list(records.values()), count


def digest(data: dict) -> str:
    return hashlib.sha256(
        json.dumps(
            data, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def verified(snapshot: dict, query: Query) -> bool:
    return (
        isinstance(snapshot, dict)
        and all(snapshot.get(k) == v for k, v in query.identity.items())
        and isinstance(snapshot.get("rows"), list)
        and snapshot.get("sha256")
        == digest({k: v for k, v in snapshot.items() if k != "sha256"})
    )


def age_days(snapshot: dict, now: datetime) -> float | None:
    try:
        date = datetime.fromisoformat(snapshot["retrieved_at"])
        return (now - date).total_seconds() / 86400
    except (KeyError, ValueError, TypeError):
        return None


def _fetch(query: Query, timeout_s: float) -> dict:
    """Retry one dropped catalog connection within the original time budget."""
    started = time.monotonic()
    try:
        return _request_snapshot(query, timeout_s)
    except (requests.exceptions.SSLError, requests.exceptions.ReadTimeout):
        raise
    except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
        remaining = timeout_s - (time.monotonic() - started) - 0.35
        if remaining < 1:
            raise
        time.sleep(0.35)
        return _request_snapshot(query, remaining)


def _request_snapshot(query: Query, timeout_s: float) -> dict:
    started = time.monotonic()
    body = bytearray()
    with requests.Session() as session:
        session.trust_env = False  # never use ambient credentials or .netrc
        with session.get(
            query.endpoint,
            params=query.params,
            timeout=(min(4, timeout_s), timeout_s),
            stream=True,
            allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}")
            for chunk in response.iter_content(32768):
                body.extend(chunk)
                if time.monotonic() - started > timeout_s:
                    raise ValueError("Catalog response timed out")
                if len(body) > _MAX_RESPONSE:
                    raise ValueError("Oversize catalog response")
    rows, count = (
        query.parser(bytes(body)) if query.parser else _parse(query, bytes(body))
    )
    snapshot = dict(
        query.identity,
        retrieved_at=datetime.now(timezone.utc).isoformat(),
        response_sha256=hashlib.sha256(body).hexdigest(),
        response_rows=count,
        truncated=count > query.row_limit,
        rows=rows,
    )
    return dict(snapshot, sha256=digest(snapshot))


def _write(path: Path, snapshot: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        try:
            json.dump(snapshot, tmp, allow_nan=False, separators=(",", ":"))
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def resolve(
    query: Query,
    *,
    cache_dir: Path | None,
    online: bool,
    replay: dict | None,
    now: datetime,
    timeout_s: float,
    refresh: bool = False,
) -> tuple[dict | None, dict]:
    """Inspect replay, then cache, then (only on opt-in) a bounded request. Retain stale hits."""
    path = (
        Path(cache_dir) / ("catalog-" + digest(query.identity) + ".json")
        if cache_dir
        else None
    )
    report = dict(query.identity, status="not_checked", rows=0)
    snapshot = replay
    if snapshot is not None:
        if not verified(snapshot, query):
            raise ValueError("Catalog replay identity or checksum mismatch")
        report["origin"] = "replay"
    elif path and path.exists():
        try:
            if path.stat().st_size > _MAX_RESPONSE * 2:
                raise ValueError
            cached = json.loads(path.read_bytes())
            if not verified(cached, query):
                raise ValueError
            snapshot = cached
            report["origin"] = "cache"
        except (OSError, TypeError, ValueError):
            report.update(
                status="invalid_cache", cache_error="Cache read or verification failed"
            )
    age = age_days(snapshot, now) if snapshot else None
    ttl = 1 if query.catalog.startswith("NASA ") else 30
    stale = age is None or age < -0.005 or age > ttl
    if replay is None and online and (stale or refresh):
        try:
            snapshot = _fetch(query, timeout_s)
            report["origin"] = "live"
            stale, age = False, 0.0
            if path:
                try:
                    _write(path, snapshot)
                except OSError:
                    report["cache_error"] = "Could not persist snapshot"
        except (
            requests.RequestException,
            csv.Error,
            KeyError,
            ValueError,
            TypeError,
            OverflowError,
        ) as error:
            # Do not include query URLs, service error pages, local paths or raw exception text.
            message = (
                str(error)
                if re.fullmatch(r"HTTP \d{3}", str(error))
                else type(error).__name__
            )
            report.update(status="unavailable", error=message)
    if snapshot:
        status = "truncated" if snapshot["truncated"] else "stale" if stale else "ok"
        if status == "ok" and "error" in report:
            status = "refresh_failed"
        report.update(
            status=status,
            age_days=age,
            ttl_days=ttl,
            rows=len(snapshot["rows"]),
            stale=stale,
            **{
                key: snapshot[key]
                for key in (
                    "response_sha256",
                    "response_rows",
                    "truncated",
                    "sha256",
                    "retrieved_at",
                )
            },
        )
    return snapshot, report
