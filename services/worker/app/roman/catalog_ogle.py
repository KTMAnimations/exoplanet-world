"""Targeted checks of published OGLE bulge catalogs via the VizieR mirror.

These published tables exclude current early warnings and private photometry.
"""

from __future__ import annotations

import math
import re
from functools import partial
from urllib.parse import quote

import erfa

from .catalog_sources import Query, _VIZIER, number

INDEX = "OGLE bulge"
PARAMETERS = "OGLE parameters"
PUBLIC = {INDEX, PARAMETERS}
_BINARY = "J/AcA/66/405/ident"
_RR = "J/AcA/69/321/blgident"
_PLANET = "J/AcA/73/127/table3"
_CEPHEID = "J/AcA/70/101/ident"
_TABLES = (_BINARY, _RR, _PLANET, _CEPHEID)
_REFERENCES = {
    table: "https://cdsarc.cds.unistra.fr/viz-bin/cat/" + table.rsplit("/", 1)[0]
    for table in _TABLES
}
REFERENCES = [
    "https://ogle.astrouw.edu.pl/main/collections.html",
    *_REFERENCES.values(),
]
_LIMIT = 64


def in_bulge(ra: float, dec: float) -> bool:
    """Broad screening envelope, not a claim of complete survey coverage."""
    lon, lat = erfa.icrs2g(math.radians(ra), math.radians(dec))
    return (
        abs(math.remainder(math.degrees(lon), 360)) <= 20
        and abs(math.degrees(lat)) <= 15
    )


def _tables(body: bytes, expected: tuple[str, ...]):
    table, header = None, None
    seen = set()
    metadata = set()
    for line in body.decode("utf-8-sig").splitlines():
        if line.startswith("#Name:"):
            table = line.partition(":")[2].strip()
            header = None
            if table in expected:
                seen.add(table)
            continue
        if line.lower().startswith("#info") and re.search(
            r"\b(error|overflow)\b", line, re.I
        ):
            raise ValueError("VizieR query failed")
        if table not in expected:
            continue
        if line.startswith("#Column"):
            metadata.add(table)
        if not line.strip() or line.startswith("#"):
            continue
        cells = [field.strip() for field in line.split("\t")]
        if header is None:
            if "Star" not in cells and "Name" not in cells:
                raise ValueError("Missing OGLE table header")
            header = cells
            continue
        if line.startswith("-") or cells[0] in ("arcsec", ""):
            continue
        if len(cells) != len(header):
            raise ValueError("Truncated OGLE record")
        yield table, dict(zip(header, cells))
    # VizieR includes table and column metadata even for a true empty cone.
    if seen != set(expected) or metadata != seen:
        raise ValueError("Incomplete OGLE response")


def _angle(value: str, *, hours=False) -> float:
    h, m, s = map(float, value.replace(":", " ").split())
    if not (0 <= m < 60 and 0 <= s < 60):
        raise ValueError("Invalid sexagesimal coordinates")
    decimal = math.copysign(abs(h) + m / 60 + s / 3600, h)
    return decimal * 15 if hours else decimal


def _index(body: bytes):
    records = []
    for table, entry in _tables(body, _TABLES):
        if len(records) == _LIMIT:
            return records, len(records) + 1
        name = entry.get("Star") or entry.get("Name", "")
        if not re.fullmatch(r"OGLE-[A-Za-z0-9-]{3,48}", name):
            raise ValueError("Unexpected OGLE identifier")
        ra, dec = _angle(entry["RAJ2000"], hours=True), _angle(entry["DEJ2000"])
        if not (0 <= ra < 360 and -90 <= dec <= 90):
            raise ValueError("Invalid OGLE position")
        subtype = entry.get("Type", entry.get("Mode", ""))
        obj = dict(
            name=name,
            ra_deg=ra,
            dec_deg=dec,
            classification="variable",
            table=table,
            reference_url=_REFERENCES[table],
            object_url="https://ogledb.astrouw.edu.pl/~ogle/OCVS/getobj.php?s="
            + quote(name),
            ogle_iv_id=entry.get("OGLEIV") or entry.get("OGLE-IV"),
        )
        if table == _BINARY:
            obj["classification"] = (
                "eclipsing_binary" if subtype in ("C", "NC", "EC") else "variable"
            )
            obj["variable_class"] = {
                "C": "contact",
                "EC": "contact",
                "NC": "non-contact",
                "ELL": "ellipsoidal",
                "CV": "cataclysmic",
            }.get(subtype, subtype)
            obj["subtype"] = subtype
        elif table == _RR:
            obj.update(variable_class="RR Lyrae", subtype=subtype)
        elif table == _CEPHEID:
            obj.update(variable_class="Cepheid", subtype=subtype)
        elif table == _PLANET:
            tc, duration = number(entry.get("Tc")), number(entry.get("T14"))
            obj.update(
                classification="candidate",
                method="Transit",
                period_days=number(entry.get("Porb")),
                time_system="BJD_TDB",
                epoch=2450000 + tc if tc is not None else None,
                duration_hours=duration * 24 if duration else None,
                depth=number(entry.get("delta")),
            )
        records.append({k: v for k, v in obj.items() if v is not None and v != ""})
    return records, len(records)


def field_query(ra: float, dec: float) -> Query:
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("Invalid OGLE cone")
    return Query(
        INDEX,
        _VIZIER,
        {
            "-source": ",".join(_TABLES),
            "-c": f"{ra:.9f} {dec:+.9f}",
            "-c.rs": 10,
            "-out.max": _LIMIT + 1,
            "-out.all": "1",
        },
        "",
        reference=REFERENCES[0],
        row_limit=_LIMIT,
        parser=_index,
    )


def _parameters(table: str, name: str, body: bytes):
    results = []
    for _, row in _tables(body, (table,)):
        if (row.get("Star") or row.get("Name")) != name:
            raise ValueError("Unrelated OGLE period")
        binary = table.startswith("J/AcA/66/405/")
        period = number(row["Porb"] if binary else row.get("Per", row.get("Per1")))
        offset = number(row["T0"] if binary else row.get("t0", row.get("t0.1")))
        obj = dict(
            name=name,
            period_days=period,
            time_system="HJD",
            parameter_table=table,
            epoch=2450000 + offset if offset is not None else None,
            epoch_definition="primary eclipse" if binary else "maximum brightness",
        )
        if binary:
            primary = number(row["Depth"])
            obj.update(
                band="I",
                primary_depth_mag=primary,
                secondary_depth_mag=number(row["Depth2"]),
                depth=1 - 10 ** (-0.4 * primary) if primary is not None else None,
            )
        else:
            obj.update(
                period_err_days=number(row.get("e_Per", row.get("e_Per1"))),
                fundamental_period_days=number(row.get("Per0")),
            )
        results.append({k: v for k, v in obj.items() if v is not None})
    if len(results) != 1 or results[0].get("period_days", 0) <= 0:
        raise ValueError("Missing or ambiguous OGLE period")
    return results, 1


def period_query(rows: list[dict], ra: float, dec: float) -> Query | None:
    """Use one additional exact identifier lookup for the closest eligible published variable."""
    options = []
    for row in rows:
        table = row.get("table")
        if table not in (_BINARY, _RR):
            continue
        sep = (
            math.degrees(
                erfa.seps(*map(math.radians, (ra, dec, row["ra_deg"], row["dec_deg"])))
            )
            * 3600
        )
        if sep <= 5:
            options.append((sep, row["name"], row))
    if not options:
        return None
    _, name, record = min(options, key=lambda option: option[:2])
    if not re.fullmatch(r"OGLE-BLG-(ECL|ELL|RRLYR)-[0-9]{4,7}", name):
        return None
    if record["table"] == _BINARY:
        table = "J/AcA/66/405/" + ("ell" if "-ELL-" in name else "ecl")
        key = "Star"
    else:
        table = "J/AcA/69/321/" + {"RRd": "blgrrd", "aRRd": "blgarrd"}.get(
            record.get("subtype"), "blgrrabc"
        )
        key = "Name"
    return Query(
        PARAMETERS,
        _VIZIER,
        {"-source": table, key: name, "-out.all": "1", "-out.max": 2},
        "",
        reference=record["reference_url"],
        row_limit=1,
        parser=partial(_parameters, table, name),
    )
