"""Resolve unique NASA planets and candidates without guessing an identity."""
import json
import math
import re
import time
import urllib.parse
import urllib.request

ARCHIVE = "https://exoplanetarchive.ipac.caltech.edu"


def planet_catalog_key(name):
    # Keep component letters, planet suffixes, decimals and coordinate signs.
    name = re.sub(r"[\u2010-\u2015]", "-", name.strip().lower())
    name = re.sub(r"([jb]\d{4,}(?:\.\d+)?)-(?=\d)", r"\1−", name)
    name = re.sub(r"^(bd|cd|cpd)\s*-\s*(?=\d)", r"\1−", name)
    return re.sub(r"[\s_\-]", "", name)


PLANET_NAME_PATTERN = r"^(?:[^\x00-\x1f\x7f/\\]+ [b-z]|(?i:TOI|KOI|EPIC)[ _-]?\d+\.\d{2})$"


def planet_host(name):
    name = name.strip()
    if not re.fullmatch(PLANET_NAME_PATTERN, name):
        return None
    return name.rsplit(" ", 1)[0] if re.search(r" [b-z]$", name) else name.rsplit(".", 1)[0]


def _position(row, planet_name, host_name=None):
    ra, dec = row.get("ra"), row.get("dec")
    if (any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in (ra, dec))
            or not 0 <= ra < 360 or not -90 <= dec <= 90):
        raise ValueError("Invalid NASA target coordinates")
    return {"ra": float(ra), "dec": float(dec), "planet_name": planet_name,
            **({"host_name": host_name} if isinstance(host_name, str) and host_name.strip() else {})}


def _candidate_coordinates(name, request):
    match = re.fullmatch(r"(toi|koi|epic)(\d+)\.(\d{2})", planet_catalog_key(name))
    if not match:
        return None
    mission, number, suffix = match.groups()
    number = str(int(number))
    host = f"{mission.upper()}{' ' if mission == 'epic' else '-'}{number}"
    canonical = f"{host}.{suffix}"
    if mission == "toi":
        column, expected = "toi", f"{number}.{suffix}"
        query = f"select toi,ra,dec from toi where toi = '{expected}'"
    elif mission == "koi":
        column, expected = "kepoi_name", f"K{int(number):05d}.{suffix}"
        query = f"select kepoi_name,ra,dec from cumulative where kepoi_name = '{expected}'"
    else:
        column, expected = "epic_candname", canonical
        key = planet_catalog_key(canonical)
        query = ("select epic_candname,ra,dec from k2pandc where "
                 f"lower(replace(replace(epic_candname,' ',''),'-','')) = '{key}' and default_flag = 1")
    rows = request("/TAP/sync", {"query": query, "format": "json"})
    if not isinstance(rows, list):
        raise ValueError("Invalid NASA candidate table")
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError("Ambiguous NASA candidate")
    row = rows[0]
    if (not isinstance(row, dict) or not isinstance(row.get(column), str)
            or planet_catalog_key(row[column]) != planet_catalog_key(expected)):
        raise ValueError("NASA returned a different candidate")
    return _position(row, canonical, host)


def resolve_planet_coordinates(planet_name, *, timeout_seconds=8):
    """Prefer confirmed identities; exact candidate catalogs supply missing positions."""
    deadline = time.monotonic() + timeout_seconds

    def request(path, params):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("NASA target lookup timed out")
        url = ARCHIVE + path + "?" + urllib.parse.urlencode(params)
        with urllib.request.urlopen(url, timeout=remaining) as response:
            return json.load(response)

    def coordinates(name):
        quoted = planet_catalog_key(name).replace("−", "").replace("'", "''")
        query = "select pl_name,hostname,ra,dec from pscomppars where lower(replace(replace(replace(pl_name,'-',''),' ',''),'_','')) = '" + quoted + "'"
        rows = request("/TAP/sync", {"query": query, "format": "json"})
        if not isinstance(rows, list):
            raise ValueError("Invalid NASA target table")
        if not rows:
            return None
        if len(rows) != 1:
            raise ValueError("Ambiguous NASA target")
        row = rows[0]
        if (not isinstance(row, dict) or not isinstance(row.get("pl_name"), str)
                or planet_catalog_key(row["pl_name"]) != planet_catalog_key(name)):
            raise ValueError("NASA returned a different planet")
        return _position(row, row["pl_name"], row.get("hostname"))

    direct = coordinates(planet_name)
    if direct is not None:
        return direct
    # MicroObservatory uses HATP-10, while NASA's name resolver requires
    # HAT-P-10 to discover its independently named WASP-11 planet alias.
    alias_name = re.sub(r"^hat[\s_-]*p[\s_-]*(?=\d)", "HAT-P-", planet_name.strip(), flags=re.I)
    aliases = request("/cgi-bin/Lookup/nph-aliaslookup.py", {"objname": alias_name})
    if not isinstance(aliases, dict) or not isinstance(aliases.get("manifest"), dict):
        raise ValueError("Invalid NASA aliases")
    status = aliases["manifest"].get("lookup_status")
    if status == "System Not Found":
        return _candidate_coordinates(planet_name, request)
    if status != "OK":
        raise ValueError("NASA aliases unavailable")
    try:
        planets = aliases["system"]["objects"]["planet_set"]["planets"]
    except (KeyError, TypeError) as exc:
        raise ValueError("Invalid NASA planets") from exc
    if not isinstance(planets, dict):
        raise ValueError("Invalid NASA planets")
    matches = []
    for planet in planets.values():
        alias_set = planet.get("alias_set") if isinstance(planet, dict) else None
        if (isinstance(alias_set, dict) and isinstance(alias_set.get("default_name"), str)
                and isinstance(alias_set.get("aliases"), list)
                and any(isinstance(alias, str) and planet_catalog_key(alias) == planet_catalog_key(planet_name)
                        for alias in alias_set["aliases"])):
            matches.append(alias_set["default_name"])
    if len(matches) > 1:
        return None
    # The direct query already checked formatting-equivalent names. Candidate
    # aliases commonly repeat that identity; do not spend the deadline twice.
    confirmed = coordinates(matches[0]) if matches and planet_catalog_key(matches[0]) != planet_catalog_key(planet_name) else None
    return confirmed if confirmed is not None else _candidate_coordinates(planet_name, request)


def planet_proper_motion(planet_name, *, timeout_seconds=4):
    """NASA's proper motion for a confirmed planet's host in mas/yr, or None when it lists none."""
    quoted = planet_catalog_key(planet_name).replace("−", "").replace("'", "''")
    query = ("select pl_name,sy_pmra,sy_pmdec from pscomppars where "
             "lower(replace(replace(replace(pl_name,'-',''),' ',''),'_','')) = '" + quoted + "'")
    url = ARCHIVE + "/TAP/sync?" + urllib.parse.urlencode({"query": query, "format": "json"})
    with urllib.request.urlopen(url, timeout=timeout_seconds) as response:
        rows = json.load(response)
    if not isinstance(rows, list):
        raise ValueError("Invalid NASA target table")
    if len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    motion = rows[0].get("sy_pmra"), rows[0].get("sy_pmdec")
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in motion):
        return None
    return {"pmra": float(motion[0]), "pmdec": float(motion[1])}


def provider_target_aliases(name, *, timeout_seconds=8):
    """Host search names derived only from planet aliases in NASA's system response."""
    alias_name = re.sub(r"^hat[\s_-]*p[\s_-]*(?=\d)", "HAT-P-", name.strip(), flags=re.I)
    url = ARCHIVE + "/cgi-bin/Lookup/nph-aliaslookup.py?" + urllib.parse.urlencode({"objname": alias_name})
    with urllib.request.urlopen(url, timeout=timeout_seconds) as response:
        data = json.load(response)
    if not isinstance(data, dict) or data.get("manifest", {}).get("lookup_status") != "OK":
        return []
    planets = data.get("system", {}).get("objects", {}).get("planet_set", {}).get("planets", {})
    if not isinstance(planets, dict):
        return []
    results = []
    full_planet = planet_host(name) is not None
    for item in planets.values():
        aliases = item.get("alias_set", {}).get("aliases", []) if isinstance(item, dict) else []
        if not isinstance(aliases, list) or any(not isinstance(alias, str) for alias in aliases):
            continue
        hosts = [host for alias in aliases if (host := planet_host(alias))]
        candidates = aliases if full_planet else hosts
        if any(planet_catalog_key(alias) == planet_catalog_key(name) for alias in candidates):
            results.extend(hosts)
    # Cap only the returned source names; provider requests have a separate time
    # bound and report truncation instead of claiming exhaustive coverage.
    return list(dict.fromkeys(results))
