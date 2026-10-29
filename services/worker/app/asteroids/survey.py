"""Plan bounded blind image searches from exposure metadata, never object labels."""
from __future__ import annotations
from datetime import date, timedelta
import math
from pathlib import Path
import re

from .archive import ArchiveError, query
from ..rubin.storage import digest, file_hash

VERSION = 'archive-fields-v1'
BATCH_FIELDS = 6
MAX_FIELDS = 72
REVIEW_BUFFER = 12


def separation(ra1, dec1, ra2, dec2):
    dra = (ra1-ra2+180) % 360-180
    return math.hypot(dra*math.cos(math.radians((dec1+dec2)/2)), dec1-dec2)


def repeated_pointings(rows):
    """Independent exposure inventory; require a same-filter two-hour sequence."""
    from astropy.time import Time
    clean = []
    for row in rows:
        try:
            ra, dec = float(row['ra_j2000']), float(row['dec_j2000'])
            stamp = str(row['date_obs']); mjd = float(Time(stamp, scale='utc').mjd)
            if not re.fullmatch(r'ct4m[0-9]{8}t[0-9]{6}', row['obs_id']) or not (0 <= ra < 360 and -70 <= dec <= 70): continue
            clean.append({**row, 'ra': ra, 'dec': dec, 'mjd': mjd, 'date': stamp[:10]})
        except (ValueError, KeyError, TypeError): continue
    groups, used = [], set()
    for row in sorted(clean, key=lambda r: r['mjd']):
        if row['obs_id'] in used: continue
        group = [r for r in clean if r['date'] == row['date'] and r['filter'] == row['filter']
                 and 0 <= (r['mjd']-row['mjd'])*1440 <= 120
                 and separation(r['ra'], r['dec'], row['ra'], row['dec']) < .12]
        if len({r['obs_id'] for r in group}) < 4: continue
        used.update(r['obs_id'] for r in group)
        groups.append({**row, 'exposures': len(group)})
    # Ecliptic latitude selects productive sky regions, without asteroid labels.
    def rank(r):
        from astropy.coordinates import get_sun
        ra, dec, eps = map(math.radians, (r['ra'], r['dec'], 23.439291))
        latitude = abs(math.degrees(math.asin(math.sin(dec)*math.cos(eps)-math.cos(dec)*math.sin(eps)*math.sin(ra))))
        sun = get_sun(Time(r['mjd'], format='mjd'))
        sr, sd = sun.ra.rad, sun.dec.rad
        elongation = math.degrees(math.acos(max(-1, min(1, math.sin(dec)*math.sin(sd)+math.cos(dec)*math.cos(sd)*math.cos(ra-sr)))))
        return elongation < 120, not r['filter'].startswith('VR'), latitude+(180-elongation)*.15, -r['mjd'], r['obs_id']
    return sorted(groups, key=rank)


def plan(directory, checkpoint=lambda: None, *, before=None):
    directory = Path(directory)
    columns = 'obs_id,date_obs,ra_j2000,dec_j2000,filter'
    base = f"select {columns} from ivoa_nsa.exposure where instrument='DECam' and proctype='InstCal' and prodtype='image' "
    cursors = before if isinstance(before, dict) else {'all': before, 'broad': before}
    def older(kind):
        cursor = cursors.get(kind)
        if not cursor: return ''
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+', cursor): raise ArchiveError('Invalid archive cursor')
        return f"and date_obs < '{cursor}' "
    rows, receipt = query(base+older('all')+'order by date_obs desc,obs_id limit 512', directory/'inventory')
    broad, broad_receipt = query(base+older('broad')+"and filter like 'VR%' order by date_obs desc,obs_id limit 512", directory/'inventory')
    # Keep independent cursors: the broad-filter inventory may be years older.
    # Using its date for both would silently skip intervening ordinary exposures.
    cursor = {'all': min((r['date_obs'] for r in rows), default=cursors.get('all')),
              'broad': min((r['date_obs'] for r in broad), default=cursors.get('broad'))}
    # Broad visible exposures collect more light for moving point sources. Both
    # inventories contain exposure metadata only, not preselected detections.
    rows = list({r['obs_id']:r for r in [*rows,*broad]}.values())
    sources = [receipt,broad_receipt]; pointings = repeated_pointings(rows)
    fallback = False
    if not pointings and not before:
        # A documented public observing night, chosen for cadence, not detections.
        # This is archive research, not a claim that the images are newly taken.
        rows, receipt = query(base+"and date_obs >= '2016-05-04' and date_obs < '2016-05-05' order by date_obs,obs_id limit 1024", directory/'inventory')
        sources.append(receipt); pointings = repeated_pointings(rows); fallback = True
    fields, seen, footprints = [], set(), []
    for pointing in pointings[:6]:
        checkpoint()
        products, receipt = query("select obs_id,s_ra,s_dec,access_url,exptime from ivoa_nsa.siav1 "
            f"where obs_id='{pointing['obs_id']}' and proctype='InstCal' and prodtype='image' "
            "and exptime >= 30 order by s_dec,s_ra,access_url limit 257", directory/'detectors')
        sources.append(receipt)
        if len(products) >= 257: continue  # Do not analyze a truncated inventory.
        tiles = []
        for product in products:
            try:
                if not re.search(r'_ooi_[^/]+_v[0-9]+\.fits(?:\.fz)?&', product['access_url']): continue
                ra, dec = float(product['s_ra']) % 360, float(product['s_dec'])
                if not math.isfinite(ra+dec) or abs(dec) > 70: continue
                # Detector centers avoid the mosaic's gaps and most dither edges.
                key = (pointing['date'], round(ra, 3), round(dec, 3))
                if key in seen: continue
                if any(day == pointing['date'] and separation(ra,dec,x,y) < .075 for day,x,y in footprints): continue
                seen.add(key)
                footprints.append((pointing['date'],ra,dec))
                tiles.append({'date': pointing['date'], 'ra': round(ra, 7), 'dec': round(dec, 7), 'start_utc': pointing['date_obs']})
            except (KeyError, ValueError, TypeError): continue
        # Spread each batch across detector rows instead of repeatedly testing an edge.
        fields.extend(tiles[::3]+tiles[1::3]+tiles[2::3])
        if len(fields) >= MAX_FIELDS: break
    fields = fields[:MAX_FIELDS]
    if not fields: raise ArchiveError('No repeated public image fields were found. Retry the archive search later.')
    return {'version': VERSION, 'fields': fields, 'sources': sources, 'fallback_night': fallback, 'inventory_cursor': cursor,
            'sha256': digest([fields, sources]), 'planner_sha256': file_hash(Path(__file__)),
            'scope': 'Blind pixel searches selected from exposure cadence, broad visible filters, near-opposition geometry and detector footprints; no asteroid detection catalog selected the targets.'}


def duplicate(track, previous):
    """Overlapping cutouts may detect the same object with different local IDs."""
    positions = {o['exposure']: o for o in previous['observations']}
    shared = [(o, positions[o['exposure']]) for o in track['observations'] if o['exposure'] in positions]
    return len(shared) >= 2 and all(separation(a['ra'], a['dec'], b['ra'], b['dec'])*3600 < 1 for a,b in shared)


def followup_fields(track):
    """Bounded linear search hypotheses, never asserted cross-night identities."""
    observations = sorted(track['observations'], key=lambda o: o['mjd_utc'])
    first, last = observations[0], observations[-1]
    dt = last['mjd_utc']-first['mjd_utc']
    if dt <= 0: raise ArchiveError('Distinct measurement times are required for follow-up')
    dra = ((last['ra']-first['ra']+180) % 360-180)/dt
    ddec = (last['dec']-first['dec'])/dt
    night = date.fromisoformat(first['date_utc'][:10])
    fields = []
    # Adjacent nights minimize extrapolation; both directions can recover archives.
    for offset in (1, -1, 2, -2, 3, -3, 4, -4):
        day = night+timedelta(days=offset)
        if day >= date.today() or day < date(2012,1,1): continue
        dec = last['dec']+ddec*offset
        if abs(dec) > 70: continue
        fields.append({'date': day.isoformat(), 'ra': round((last['ra']+dra*offset) % 360, 7), 'dec': round(dec, 7)})
    return fields
