"""Public reference rosters, frozen before Rubin flux retrieval."""
from __future__ import annotations

import math

import requests
from astropy.coordinates import SkyCoord
from astropy import units as u

from .adapter import RubinError, background_query
from .models import Target
from .storage import digest, now

NASA_TAP = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"


def reference_roster(ra, dec, radius_deg):
    if not (0 <= ra < 360 and -90 <= dec <= 90 and 0 < radius_deg <= 20):
        raise RubinError("Choose a field radius between zero and twenty degrees")
    center = SkyCoord(ra=ra * u.deg, dec=dec * u.deg)
    # PS default rows preserve a single publication's parameter set. Composite
    # values can mix incompatible ephemerides from different publications.
    queries = {
        "confirmed": "SELECT pl_name,hostname,ra,dec,pl_orbper,pl_tranmid,pl_tsystemref,pl_trandur,pl_trandep,pl_refname "
                     "FROM ps WHERE default_flag=1 AND tran_flag=1 AND pl_controv_flag=0 AND pl_orbper IS NOT NULL",
        "toi": "SELECT toi,tid,ra,dec,tfopwg_disp,pl_orbper,pl_tranmid,pl_trandurh,pl_trandep "
               "FROM toi WHERE pl_orbper IS NOT NULL AND tfopwg_disp IN ('FP','PC','APC')",
    }
    targets, snapshots = [], {}
    for kind, query in queries.items():
        try:
            response = requests.get(NASA_TAP, params={"query": query, "format": "json"}, timeout=(15, 90))
            response.raise_for_status()
            rows = response.json()
            if not isinstance(rows, list) or len(rows) > 50000:
                raise ValueError("Unexpected catalogue result")
        except (requests.RequestException, ValueError):
            raise RubinError("NASA reference catalogue could not be retrieved; retry before freezing the roster") from None
        snapshots[kind] = {"endpoint": NASA_TAP, "query": query, "retrieved_at": now(), "sha256": digest(rows), "rows": rows}
        for row in rows:
            if not all(isinstance(row.get(k), (int, float)) and math.isfinite(row[k]) for k in ("ra", "dec", "pl_orbper")):
                continue
            if not 0 < row["pl_orbper"] <= 10000 or center.separation(SkyCoord(row["ra"] * u.deg, row["dec"] * u.deg)).deg > radius_deg:
                continue
            confirmed = kind == "confirmed"
            frame = str(row.get("pl_tsystemref") or "").upper().replace("_", "").replace("-", "").replace(" ", "")
            epoch = row.get("pl_tranmid") if confirmed and frame == "BJDTDB" else None
            duration = row.get("pl_trandur") if confirmed else row.get("pl_trandurh")
            depth = row.get("pl_trandep")
            target = Target(host=str(row["hostname"]) if confirmed else f"TIC {row['tid']}", ra=row["ra"], dec=row["dec"],
                            signal_name=str(row["pl_name"]) if confirmed else f"TOI {row['toi']}",
                            catalog_snapshot_sha256=snapshots[kind]["sha256"],
                            label="confirmed" if confirmed else "false_positive" if row["tfopwg_disp"] == "FP" else "candidate",
                            period=row["pl_orbper"], epoch_bjd_tdb=epoch,
                            duration_hours=duration if duration and 0 < duration <= 100 else None,
                            depth_ppm=depth * (10000 if confirmed else 1) if depth and 0 < depth * (10000 if confirmed else 1) <= 1e6 else None,
                            reference=(str(row.get("pl_refname") or "NASA PS default reference") if confirmed else
                                       f"NASA TOI {row['toi']}, TFOPWG {row['tfopwg_disp']}; snapshot {snapshots[kind]['sha256']}")[:1000],
                            timing_reference=f"NASA PS pl_tsystemref={row['pl_tsystemref']}; same default reference" if epoch else None)
            targets.append(target)
    # Duplicate catalogue rows must not inflate the denominator.
    unique = {(t.host, t.period): t for t in targets}
    return list(unique.values()), {"field": {"ra": ra, "dec": dec, "radius_deg": radius_deg}, "catalogues": snapshots,
                                  "timing_policy": "Only explicitly BJD TDB epochs are imported. Others remain period-only until the publication is checked"}


def background_roster(archive, ra, dec, radius_deg, limit=50):
    schema = archive.schema()
    columns = schema["columns"]["Object"]
    required = {"refExtendedness", "r_psfMag"}
    if not required <= columns.keys():
        raise RubinError("Object morphology/brightness columns changed; review background selection")
    query = background_query(ra, dec, radius_deg, limit)
    query = query.replace(" ORDER BY", " AND refExtendedness=0 AND r_psfMag BETWEEN 16 AND 21 ORDER BY")
    rows, record = archive.query(query, maxrec=limit + 1)
    targets = [Target(object_id=str(int(r["objectId"])), host=f"Rubin {int(r['objectId'])}",
                      ra=float(r["coord_ra"]), dec=float(r["coord_dec"])) for r in rows]
    return targets, {"query": record, "selection": "First objectIds in the declared field; point-like in reference band; 16 <= r <= 21; no flux-dependent selection",
                     "population_note": "This bounded pilot cohort is not a random sample of all Rubin stars"}
