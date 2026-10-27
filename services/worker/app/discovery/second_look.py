"""Second look: SPOC threshold-crossing events (TCEs) that never became TOIs.

SPOC publishes Data Validation statistics for every TCE. Triage only reads those
published measurements and NASA's TOI catalogue: it never changes a measurement,
and a hidden signal stays stored and viewable. Reviewers send signals to
Investigations, which measure them independently at SPOC's ephemeris.

Rules were chosen on TCEs that became TOIs with a follow-up disposition and are
re-measured on every load, split by a TIC hash, so the planet loss of hiding
stays visible (``validation`` in the status).
"""
from __future__ import annotations

import bisect
import csv
import hashlib
import io
import json
import math
import sqlite3
import threading
import time
from functools import lru_cache
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from .archive import ArchiveError, atomic_json, request_bytes, root, tic_id

TRIAGE_VERSION = 'second-look-triage-6'
TCE_RUNS = (
    ('tess2018206190142-s0001-s0096',
     'https://archive.stsci.edu/missions/tess/catalogs/tce/tess2018206190142-s0001-s0096_dvr-tcestats.csv'),
)
TOI_URL = 'https://exoplanetarchive.ipac.caltech.edu/TAP/sync'
TOI_QUERY = 'select tid,toi,tfopwg_disp,pl_orbper,toi_created,ra,dec from toi'
PLANET_QUERY = 'select pl_name,tic_id,ra,dec,pl_orbper from pscomppars where tran_flag=1 and pl_orbper is not null'
MAST_URL = 'https://mast.stsci.edu/api/v0/invoke'
CTOI_URL = 'https://exofop.ipac.caltech.edu/tess/download_ctoi.php'
SIMBAD_URL = 'https://simbad.cds.unistra.fr/simbad/sim-tap/sync'
# SIMBAD object types that name a stellar companion. On the TOIs matched here they
# mark 2.3% of confirmed planets and 12% of false positives (26 Oct 2026), so they
# flag a signal rather than hide it. TESS-EBs is not used: it lists 11% of the
# confirmed planets at their own period.
SIMBAD_BINARIES = {'SB*': 'spectroscopic binary', 'EB*': 'eclipsing binary'}
# TFOP SG1's nearby-eclipsing-binary radius: light from a star this close can
# reach the target's aperture, so SPOC can detect a neighbor's known signal.
NEIGHBOR_ARCSEC = 150
PERIOD_RATIOS = (1, .5, 2, 1 / 3, 3)
PERIOD_TOLERANCE = .01
PAGE_SIZE = 50
DISMISS_REASONS = ('eclipsing-binary', 'nearby-source', 'systematics', 'stellar-variability', 'other')

# Thresholds follow SPOC DV / Kepler Robovetter conventions: the 7.1 sigma search
# threshold, TESS's 7.5 arcsec centroid systematic floor (Guerrero et al. 2021),
# one 21 arcsec TESS pixel and the 22 Earth-radius planet size bound.
RULES = (
    {'id': 'eb-catalog', 'kind': 'hide', 'label': 'Catalogued binary', 'description': "Already categorized: the TESS eclipsing-binary catalogs list this star at this period or a simple multiple."},
    {'id': 'known-neighbor', 'kind': 'flag', 'label': 'Known planet nearby', 'description': 'A known planet on a nearby star has this period; its light may cause the dip.'},
    {'id': 'hot-secondary', 'kind': 'hide', 'label': 'Bright secondary', 'description': "A second dip halfway between transits, too deep for a planet's reflected light (above 7.1σ)."},
    {'id': 'ghost', 'kind': 'hide', 'label': 'Halo signal', 'description': 'The dip is stronger around the star than on it, so the light comes from elsewhere.'},
    {'id': 'too-large', 'kind': 'flag', 'label': 'Large fitted radius', 'description': 'Fitted size over 22 Earth radii, too big for a planet unless another star dilutes the dip.'},
    {'id': 'binary-star', 'kind': 'flag', 'label': 'Binary star', 'description': 'SIMBAD, the database of published star data, lists the star as a binary.'},
    {'id': 'far-offset-binary', 'kind': 'hide', 'label': 'Offset binary', 'description': "The light centre moves over 21″ during the dip, and the dip looks like a binary's."},
    {'id': 'secondary', 'kind': 'flag', 'label': 'Secondary', 'description': "A second dip halfway between transits (MES above 7.1), as a binary's second eclipse makes."},
    {'id': 'odd-even', 'kind': 'flag', 'label': 'Odd/even', 'description': 'Alternate transits differ in depth (above 3σ), as two stars eclipsing at twice the period do.'},
    {'id': 'v-shaped', 'kind': 'flag', 'label': 'V-shaped', 'description': "The fit needs a body over 0.3 of the star's radius, as in a grazing binary."},
    {'id': 'offset', 'kind': 'flag', 'label': 'Centroid offset', 'description': 'The light centre moves over 7.5″ during the dip (3σ), so a nearby star may cause it.'},
    {'id': 'toi-neighbor', 'kind': 'flag', 'label': 'TOI nearby', 'description': 'A TESS candidate within 2.5′ has this period or a multiple; its light may cause the dip.'},
    {'id': 'ctoi', 'kind': 'flag', 'label': 'Community candidate', 'description': 'Already submitted to ExoFOP as a community candidate (CTOI) at this period or a multiple.'},
    {'id': 'unconverged', 'kind': 'flag', 'label': 'Fit unconverged', 'description': 'The TESS pipeline could not fit a transit shape to it.'},
    {'id': 'binary-host', 'kind': 'flag', 'label': 'Binary host', 'description': 'Another TESS pipeline signal on this star looks like a binary.'},
    {'id': 'short-period', 'kind': 'flag', 'label': 'Under 0.5 d', 'description': 'Period under 0.5 days.'},
    {'id': 'toi-host', 'kind': 'rescue', 'label': 'Has TOI or planet', 'description': 'The star has a TESS candidate or planet at another period.'},
    {'id': 'two-transits', 'kind': 'rescue', 'label': 'Two transits', 'description': 'Two or fewer transits.'},
    {'id': 'near-threshold', 'kind': 'rescue', 'label': 'Near threshold', 'description': "MES below 9: just over the pipeline's detection limit, where few look."},
    {'id': 'evolved-host', 'kind': 'rescue', 'label': 'Large star', 'description': "Star over 3 times the Sun's radius, so a planet's dip is shallow."},
)
RULE_IDS = {rule['id'] for rule in RULES}
# SPOC DV statistics shown to reviewers, unchanged from the published file.
DETAIL_STATISTICS = ('tce_period_err', 'tce_time0bt_err', 'tce_duration_err', 'tce_depth_err', 'tce_ror', 'tce_impact',
                     'tce_model_snr', 'tce_max_sngle_ev', 'tce_robstat', 'tce_ws_maxmes', 'wst_depth', 'tce_albedo_stat',
                     'tce_ptemp_stat', 'tce_bin_oedp_stat', 'boot_fap', 'tce_cap_stat', 'tce_hap_stat', 'tce_dicco_msky',
                     'tce_dicco_msky_err', 'tce_ditco_msky', 'tce_ditco_msky_err', 'tce_steff', 'tce_slogg', 'tce_sradius',
                     'tce_full_conv', 'tce_eqt', 'tce_insol')
_loading = threading.Lock()
_thread: threading.Thread | None = None


def folder():
    path = root() / 'second-look'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _value(row, key, *, sentinel=False):
    try:
        value = float(row.get(key, ''))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or sentinel and value < 0:
        return None
    return value


def _significant(value, error, minimum):
    return value is not None and error is not None and error > 0 and value > minimum and value > 3 * error


BINARY_SIGNS = ('secondary', 'odd-even', 'v-shaped')


def triage(row, toi_host=False, binary_host=False, known_neighbor=False, toi_neighbor=False, binary_star=False, ctoi=False, eb_catalog=False):
    """Tags from SPOC's published statistics; the measurements are not altered."""
    v = lambda key, **kw: _value(row, key, **kw)
    secondary = (v('tce_ws_maxmes') or 0) > 7.1
    odd_even = (v('tce_bin_oedp_stat') or 0) > 3
    v_shaped = (v('tce_ror') or 0) > .3
    offset = _significant(v('tce_dicco_msky'), v('tce_dicco_msky_err', sentinel=True), 7.5)
    far = _significant(v('tce_dicco_msky'), v('tce_dicco_msky_err', sentinel=True), 21)
    hap, cap = v('tce_hap_stat'), v('tce_cap_stat')
    tags = {
        'eb-catalog': eb_catalog,
        'known-neighbor': known_neighbor,
        'toi-neighbor': toi_neighbor and not known_neighbor,
        'ctoi': ctoi,
        'hot-secondary': secondary and (v('tce_albedo_stat') or 0) > 3,
        'ghost': hap is not None and cap is not None and hap > 3 and hap > cap,
        'too-large': (v('tce_prad') or 0) > 22,
        'binary-star': binary_star,
        'far-offset-binary': far and (secondary or odd_even or v_shaped),
        'secondary': secondary, 'odd-even': odd_even, 'v-shaped': v_shaped, 'offset': offset,
        'unconverged': str(row.get('tce_full_conv', '')).strip().lower() in {'false', '0'},
        'binary-host': binary_host,
        'short-period': 0 < (v('tce_period') or 1) < .5,
        'toi-host': toi_host,
        'two-transits': (v('tce_num_transits') or 0) <= 2,
        'near-threshold': (v('tce_max_mult_ev') or 0) < 9,
        'evolved-host': (v('tce_sradius') or 0) > 3,
    }
    names = [rule['id'] for rule in RULES if tags[rule['id']]]
    kinds = {rule['kind'] for rule in RULES if rule['id'] in names}
    category = 3 if 'hide' in kinds else 2 if 'flag' in kinds else 1 if 'rescue' in kinds else 0
    return {'tags': names, 'hidden': category == 3, 'category': category}


def _period_match(period, others):
    return period and any(p and abs(period / p - ratio) < PERIOD_TOLERANCE * ratio
                          for p in others for ratio in PERIOD_RATIOS)


def signal_id(run, tceid):
    return str(uuid5(NAMESPACE_URL, f'exoplanet-world:second-look:{run}:{tceid}'))


def _split(tic):
    return int(hashlib.sha256(tic.encode()).hexdigest(), 16) % 2


def _known(toi_bytes, planet_bytes):
    """TOIs and confirmed transiting planets by star, and all of them by position."""
    hosts, located = {}, []
    sources = [(toi_bytes, 'tid', lambda r: f'TOI {r.get("toi")}', lambda r: (r.get('tfopwg_disp') or '').strip().upper())]
    if planet_bytes:
        sources.append((planet_bytes, 'tic_id', lambda r: r.get('pl_name'), lambda r: 'KNOWN'))
    for content, tic_column, name, disposition in sources:
        for row in csv.DictReader(io.StringIO(content.decode('utf-8-sig'))):
            try:
                tic = tic_id(row.get(tic_column))
            except ValueError:
                continue
            signal = {'tic': tic, 'name': name(row), 'toi': row.get('toi') or name(row), 'disposition': disposition(row),
                      'period': _value(row, 'pl_orbper'), 'created': row.get('toi_created'), 'ra': _value(row, 'ra'), 'dec': _value(row, 'dec')}
            hosts.setdefault(tic, []).append(signal)
            if signal['ra'] is not None and signal['dec'] is not None and signal['period']:
                located.append(signal)
    located.sort(key=lambda signal: signal['dec'])
    return hosts, located


def _ctois(content):
    """ExoFOP community TOIs by star: name, period and the submitter's disposition."""
    stars = {}
    for row in csv.DictReader(io.StringIO(content.decode('utf-8-sig')), delimiter='|'):
        try:
            tic = tic_id(row.get('TIC ID'))
        except ValueError:
            continue
        stars.setdefault(tic, []).append({'name': f'TIC {row.get("CTOI")}', 'period': _value(row, 'Period (days)'),
                                          'disposition': (row.get('User Disposition') or '').strip().upper() or None,
                                          'toi': (row.get('Promoted to TOI') or '').strip() or None})
    return stars


def simbad_types(tics):
    """SIMBAD's main name and object type for each star SIMBAD knows by its TIC number."""
    found = {}
    tics = sorted(set(tics), key=int)
    for start in range(0, len(tics), 400):
        names = ','.join(f"'TIC {tic}'" for tic in tics[start:start + 400])
        query = f'SELECT i.id, b.main_id, b.otype FROM ident AS i JOIN basic AS b ON i.oidref = b.oid WHERE i.id IN ({names})'
        content = request_bytes(SIMBAD_URL, data={'request': 'doQuery', 'lang': 'adql', 'format': 'csv', 'query': query},
                                max_bytes=8 * 1024**2, timeout=120)
        for row in csv.DictReader(io.StringIO(content.decode('utf-8-sig'))):
            try:
                found[tic_id(row['id'])] = {'name': row['main_id'], 'type': row['otype']}
            except (KeyError, ValueError):
                continue
    return found


@lru_cache(maxsize=2)
def _hosts(directory, toi_digest, planet_digest):
    archive = Path(directory) / 'sources'
    planets = (archive / f'{planet_digest}.csv').read_bytes() if planet_digest else b''
    return _known((archive / f'{toi_digest}.csv').read_bytes(), planets)[0]


def host_signals(tic):
    """TOIs and planets already known on this star, from the loaded catalog snapshot.

    Shown with "Has TOI or planet" so reviewers can compare periods for aliases
    without opening ExoFOP. Read on demand; the saved index is unchanged.
    """
    current = state()
    toi, planets = (current.get('toi_catalog') or {}).get('sha256'), (current.get('planet_catalog') or {}).get('sha256')
    if not toi:
        return []
    try:
        hosts = _hosts(str(folder()), toi, planets)
    except OSError:
        return []
    return [{'name': signal['name'], 'period_days': signal['period'], 'disposition': signal['disposition']}
            for signal in hosts.get(tic_id(tic), [])][:6]


def _neighbor(tic, period, position, located, declinations):
    """The nearest confirmed planet, else TOI, on another star within NEIGHBOR_ARCSEC at this period or an alias."""
    if position is None or not period:
        return None
    ra, dec = position
    radius = NEIGHBOR_ARCSEC / 3600
    start, end = bisect.bisect_left(declinations, dec - radius), bisect.bisect_right(declinations, dec + radius)
    best = None
    for signal in located[start:end]:
        if signal['tic'] == tic or not _period_match(period, [signal['period']]):
            continue
        dx = ((signal['ra'] - ra + 180) % 360 - 180) * math.cos(math.radians(dec))
        distance = math.hypot(dx, signal['dec'] - dec) * 3600
        confirmed = signal['disposition'] in CONFIRMED
        rank = (not confirmed, distance)
        if distance <= NEIGHBOR_ARCSEC and (best is None or rank < best[0]):
            best = (rank, {'name': signal['name'], 'tic': signal['tic'], 'disposition': signal['disposition'],
                           'confirmed': confirmed, 'separation_arcsec': round(distance, 1)})
    return best[1] if best else None


CONFIRMED = {'CP', 'KP', 'KNOWN'}


def positions(tics):
    """TIC positions of the signal hosts, cached so a reload only asks MAST for new stars."""
    path = folder() / 'positions.json'
    known = json.loads(path.read_text()) if path.exists() else {}
    missing = sorted(set(tics) - known.keys(), key=int)
    for start in range(0, len(missing), 1000):
        group = missing[start:start + 1000]
        query = {'service': 'Mast.Catalogs.Filtered.Tic', 'format': 'json', 'pagesize': len(group), 'page': 1,
                 'params': {'columns': 'ID,ra,dec', 'filters': [{'paramName': 'ID', 'values': group}]}}
        try:
            result = json.loads(request_bytes(MAST_URL, data={'request': json.dumps(query)}, max_bytes=16 * 1024**2, timeout=120))
        except ValueError as exc:
            raise ArchiveError('MAST returned unreadable TIC positions.') from exc
        if result.get('status') != 'COMPLETE' or not isinstance(result.get('data'), list):
            raise ArchiveError('MAST could not return TIC positions.')
        for row in result['data']:
            ra, dec = _value(row, 'ra'), _value(row, 'dec')
            if ra is not None and dec is not None:
                known[tic_id(row['ID'])] = [ra, dec]
        for tic in group:
            known.setdefault(tic, None)  # Not in the TIC: never asked again.
        atomic_json(path, known)
    return {tic: known.get(tic) for tic in tics}


def build(tce_sources, toi_bytes, destination, planet_bytes=b'', located_tics=None, ctoi_bytes=b'', simbad=None, binaries=None):
    """Write the signal index from raw published files; returns counts and validation."""
    tois, located = _known(toi_bytes, planet_bytes)
    ctois = _ctois(ctoi_bytes) if ctoi_bytes else {}
    simbad, binaries = simbad or {}, binaries or {}
    declinations = [signal['dec'] for signal in located]
    located_tics = located_tics or {}
    destination.unlink(missing_ok=True)
    db = sqlite3.connect(destination)
    db.executescript('''create table signals(id text primary key, run text, tceid text, tic text, planet integer,
        period real, epoch_btjd real, duration_hours real, depth_ppm real, mes real, transits integer,
        radius_earth real, status text, toi text, toi_disposition text, category integer, hidden integer,
        tags text, context text, row text);
        create index queue on signals(status, hidden, category, mes);''')
    counts = {'tces': 0, 'toi_matched': 0, 'planet_matched': 0, 'rejected': 0, 'hidden': 0, 'categories': [0, 0, 0, 0], 'tags': {},
              'located': sum(1 for value in located_tics.values() if value), 'placeholder_columns': []}
    validation = {str(split): {'planets': 0, 'planets_hidden': 0, 'false_positives': 0, 'false_positives_hidden': 0,
                               'planet_categories': [0, 0, 0, 0]} for split in (0, 1)}
    for run, data in tce_sources:
        lines = (line for line in io.StringIO(data.decode('utf-8-sig')) if not line.startswith('#'))
        rows = list(csv.DictReader(lines))
        # The S1-S96 file repeats one value in every row of each fitted-parameter
        # uncertainty column. Identical values across a whole run are placeholders.
        if len(rows) >= 100:
            counts['placeholder_columns'] = sorted(set(counts['placeholder_columns']) | {
                column for column in rows[0] if column.endswith('_err') and len({row[column] for row in rows}) == 1})
        # A star's other signals are evidence too: binaries often produce several TCEs.
        binary = set()
        for row in rows:
            alone = triage(row)
            if alone['hidden'] or any(tag in alone['tags'] for tag in BINARY_SIGNS):
                binary.add((tic_id(row['ticid']), row['tceid']))
        binary_stars = {}
        for tic, tceid in binary:
            binary_stars.setdefault(tic, set()).add(tceid)
        for row in rows:
            tic = tic_id(row['ticid'])
            period = _value(row, 'tce_period')
            host = tois.get(tic, [])
            match = next((t for t in host if t['disposition'] != 'KNOWN' and _period_match(period, [t['period']])), None)
            match = match or next((t for t in host if _period_match(period, [t['period']])), None)
            neighbor = _neighbor(tic, period, located_tics.get(tic), located, declinations)
            community = next((c for c in ctois.get(tic, []) if _period_match(period, [c['period']])), None)
            star = simbad.get(tic)
            companion = SIMBAD_BINARIES.get((star or {}).get('type'))
            eclipsing = binaries.get(tic) if _period_match(period, [binaries.get(tic, {}).get('period_days')]) else None
            result = triage(row, toi_host=bool(host) and match is None,
                            binary_host=bool(binary_stars.get(tic, set()) - {row['tceid']}),
                            known_neighbor=bool(neighbor and neighbor['confirmed']), toi_neighbor=neighbor is not None,
                            binary_star=companion is not None, ctoi=community is not None, eb_catalog=eclipsing is not None)
            # The binary-catalog rule records consensus, not signal quality: the validation
            # below measures what the quality rules would hide among published TOIs.
            quality_hidden = any(rule['kind'] == 'hide' for rule in RULES if rule['id'] in result['tags'] and rule['id'] != 'eb-catalog')
            counts['tces'] += 1
            status = 'rejected' if not match else 'known' if match['disposition'] == 'KNOWN' else 'toi'
            if status == 'toi':
                counts['toi_matched'] += 1
                label = match['disposition']
                if label in {'CP', 'KP', 'FP', 'FA'}:
                    bucket = validation[str(_split(tic))]
                    planet = label in {'CP', 'KP'}
                    bucket['planets' if planet else 'false_positives'] += 1
                    bucket['planets_hidden' if planet else 'false_positives_hidden'] += quality_hidden
                    if planet:
                        bucket['planet_categories'][result['category']] += 1
            elif status == 'known':
                counts['planet_matched'] += 1
            else:
                counts['rejected'] += 1
                counts['hidden'] += result['hidden']
                counts['categories'][result['category']] += 1
                for tag in result['tags']:
                    counts['tags'][tag] = counts['tags'].get(tag, 0) + 1
            context = {'position': located_tics.get(tic), **({'neighbor': neighbor} if neighbor else {}),
                       **({'ctoi': {key: community[key] for key in ('name', 'disposition')}} if community else {}),
                       **({'simbad': {'name': star['name'], 'type': companion}} if companion else {}),
                       **({'eb_catalog': {'catalog': eclipsing.get('catalog', 'TESS EB catalog'), 'period_days': eclipsing['period_days']}} if eclipsing else {})}
            db.execute('insert into signals values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
                signal_id(run, row['tceid']), run, row['tceid'], tic, int(_value(row, 'tce_plnt_num') or 1),
                period, _value(row, 'tce_time0bt'), _value(row, 'tce_duration'), _value(row, 'tce_depth'),
                _value(row, 'tce_max_mult_ev'), int(_value(row, 'tce_num_transits') or 0), _value(row, 'tce_prad'),
                status, match['toi'] if match else None, match['disposition'] if match else None,
                result['category'], int(result['hidden']), json.dumps(result['tags']), json.dumps(context),
                json.dumps(row, separators=(',', ':'))))
    db.commit()
    db.close()
    return counts, validation


def state():
    path = folder() / 'state.json'
    current = json.loads(path.read_text()) if path.exists() else {'state': 'empty'}
    if current.get('state') == 'loading' and not (_thread and _thread.is_alive()):
        # A restart interrupted the load; the previous complete index stays usable.
        current.update(state='ready' if (folder() / 'signals.sqlite3').exists() else 'failed',
                       message='Last load interrupted. Reload.')
    return current


def _write_state(**changes):
    current = {**state(), **changes}
    atomic_json(folder() / 'state.json', current)
    return current


def load():
    """Download the published lists, then atomically replace the signal index."""
    started = time.time()
    try:
        sources = []
        for run, url in TCE_RUNS:
            data = request_bytes(url, max_bytes=192 * 1024**2, timeout=180)
            sources.append((run, url, data))
        toi = request_bytes(TOI_URL, params={'query': TOI_QUERY, 'format': 'csv'}, max_bytes=32 * 1024**2, timeout=120)
        planets = request_bytes(TOI_URL, params={'query': PLANET_QUERY, 'format': 'csv'}, max_bytes=16 * 1024**2, timeout=120)
        hosts = set()
        for _, _, data in sources:
            lines = (line for line in io.StringIO(data.decode('utf-8-sig')) if not line.startswith('#'))
            hosts.update(tic_id(row['ticid']) for row in csv.DictReader(lines))
        located = positions(hosts)
        # Community candidates and SIMBAD binaries add context only: without them the index still loads.
        extras = {}
        try:
            ctoi = request_bytes(CTOI_URL, params={'sort': 'ctoi', 'output': 'pipe'}, max_bytes=32 * 1024**2, timeout=120)
            extras['ctoi_catalog'] = {'url': CTOI_URL, 'sha256': hashlib.sha256(ctoi).hexdigest(), 'bytes': len(ctoi)}
        except (ArchiveError, OSError) as exc:
            ctoi, extras['ctoi_catalog'] = b'', {'url': CTOI_URL, 'error': str(exc)}
        try:
            simbad = simbad_types(hosts)
            extras['simbad'] = {'url': SIMBAD_URL, 'stars': len(hosts), 'found': len(simbad)}
        except (ArchiveError, OSError) as exc:
            simbad, extras['simbad'] = {}, {'url': SIMBAD_URL, 'error': str(exc)}
        # Dips keeps these catalogs current; their last download is read, never fetched here.
        from .hunt import cached_binaries
        binaries = {}
        for catalog, rows in reversed(cached_binaries()):
            binaries.update({tic: {**row, 'catalog': catalog} for tic, row in rows.items()})
        extras['eb_catalog'] = {'stars': len(binaries)}
        archive = folder() / 'sources'
        archive.mkdir(exist_ok=True)
        if ctoi:
            (archive / f'{extras["ctoi_catalog"]["sha256"]}.csv').write_bytes(ctoi)
        recorded = []
        for run, url, data in sources:
            digest = hashlib.sha256(data).hexdigest()
            (archive / f'{digest}.csv').write_bytes(data)
            recorded.append({'run': run, 'url': url, 'sha256': digest, 'bytes': len(data)})
        toi_digest, planet_digest = hashlib.sha256(toi).hexdigest(), hashlib.sha256(planets).hexdigest()
        (archive / f'{toi_digest}.csv').write_bytes(toi)
        (archive / f'{planet_digest}.csv').write_bytes(planets)
        temporary = folder() / 'signals.sqlite3.tmp'
        counts, validation = build([(run, data) for run, _, data in sources], toi, temporary, planets, located, ctoi, simbad, binaries)
        temporary.replace(folder() / 'signals.sqlite3')
        return _write_state(state='ready', message='', loaded_at=time.time(), load_seconds=round(time.time() - started, 1),
                            triage_version=TRIAGE_VERSION, sources=recorded,
                            toi_catalog={'url': TOI_URL, 'query': TOI_QUERY, 'sha256': toi_digest, 'bytes': len(toi)},
                            planet_catalog={'url': TOI_URL, 'query': PLANET_QUERY, 'sha256': planet_digest, 'bytes': len(planets)},
                            positions={'url': MAST_URL, 'service': 'Mast.Catalogs.Filtered.Tic', 'located': counts['located'], 'hosts': len(hosts)},
                            counts=counts, validation=validation, **extras)
    except (ArchiveError, OSError, ValueError, KeyError, sqlite3.Error) as exc:
        return _write_state(state='failed' if not (folder() / 'signals.sqlite3').exists() else 'ready',
                            message=f'Load failed: {exc}')


# SPOC's multi-sector lists change a few times a year; reloads are shared by
# every account, so each one waits after the last attempt.
RELOAD_SECONDS = 3600
RETRY_SECONDS = 60


def refresh():
    global _thread
    with _loading:
        if _thread and _thread.is_alive():
            return state()
        current = state()
        # New triage rules make the saved index stale; it can be rebuilt at once.
        loaded = (current.get('state') == 'ready' and not current.get('message')
                  and current.get('triage_version') == TRIAGE_VERSION)
        wait = (current.get('attempted_at') or 0) + (RELOAD_SECONDS if loaded else RETRY_SECONDS) - time.time()
        if wait > 0:
            raise ValueError(f'Reload available in {math.ceil(wait / 60)} min.')
        _write_state(state='loading', message='Loading', attempted_at=time.time())
        _thread = threading.Thread(target=load, name='second-look-load', daemon=True)
        _thread.start()
    return state()


def _decisions():
    db = sqlite3.connect(folder() / 'decisions.sqlite3')
    db.execute('''create table if not exists decisions(owner text, signal text, decision text, reason text,
        notes text, investigation text, updated real, primary key(owner, signal))''')
    return db


def _signals():
    path = folder() / 'signals.sqlite3'
    if not path.exists():
        raise ValueError('Load the lists first.')
    return sqlite3.connect(path)


def public_signal(row, decision=None):
    keys = ('id', 'run', 'tceid', 'tic', 'planet', 'period_days', 'epoch_btjd', 'duration_hours', 'depth_ppm',
            'mes', 'transits', 'radius_earth', 'status', 'toi', 'toi_disposition', 'category', 'hidden', 'tags', 'context')
    item = dict(zip(keys, row[:len(keys)]))
    item['hidden'] = bool(item['hidden'])
    item['tags'] = json.loads(item['tags'])
    item['context'] = json.loads(item['context'] or '{}')
    item['links'] = {'exofop': f'https://exofop.ipac.caltech.edu/tess/target.php?id={item["tic"]}',
                     'simbad': f'https://simbad.cds.unistra.fr/simbad/sim-id?Ident=TIC+{item["tic"]}'}
    item['decision'] = dict(zip(('decision', 'reason', 'notes', 'investigation_id', 'updated_at'), decision)) if decision else None
    return item


COLUMNS = ('id, run, tceid, tic, planet, period, epoch_btjd, duration_hours, depth_ppm, mes, transits, '
           'radius_earth, status, toi, toi_disposition, category, hidden, tags, context')


def page(owner, number=1, tag=None, hidden=False, review='open', after=None):
    """One page of the queue; ``after`` continues past a signal id in queue order.

    A cursor keeps review sessions stable while decisions remove signals from
    the open queue. An unknown cursor starts from the beginning.
    """
    if tag is not None and tag not in RULE_IDS:
        raise ValueError('Unknown tag.')
    if review not in {'open', 'investigated', 'dismissed', 'all'}:
        raise ValueError('Unknown review state.')
    with _decisions() as decisions:
        chosen = {row[0]: row[1:] for row in decisions.execute(
            'select signal, decision, reason, notes, investigation, updated from decisions where owner = ?', (str(owner),))}
    where, params = ["status = 'rejected'"], []
    if not hidden:
        where.append('hidden = 0')
    if tag:
        where.append('tags like ?')
        params.append(f'%"{tag}"%')
    db = _signals()
    try:
        rows = db.execute(f'select {COLUMNS} from signals where {" and ".join(where)} order by category, mes desc, id', params).fetchall()
        if after is not None:
            position = next((index for index, row in enumerate(rows) if row[0] == str(after)), None)
            rows = rows if position is None else rows[position + 1:]
        selected = []
        skipped = (number - 1) * PAGE_SIZE
        wanted = {'investigated': 'investigate', 'dismissed': 'dismiss'}.get(review)
        for row in rows:
            decision = chosen.get(row[0])
            if review == 'open' and decision or wanted and (not decision or decision[0] != wanted):
                continue
            if skipped:
                skipped -= 1
                continue
            selected.append(public_signal(row, decision))
            if len(selected) > PAGE_SIZE:
                break
    finally:
        db.close()
    return {'items': selected[:PAGE_SIZE], 'page': number, 'has_more': len(selected) > PAGE_SIZE}


def get(owner, identifier):
    db = _signals()
    try:
        row = db.execute(f'select {COLUMNS}, row from signals where id = ?', (str(identifier),)).fetchone()
    finally:
        db.close()
    if not row:
        raise FileNotFoundError(identifier)
    with _decisions() as decisions:
        decision = decisions.execute('select decision, reason, notes, investigation, updated from decisions where owner = ? and signal = ?',
                                     (str(owner), str(identifier))).fetchone()
    return public_signal(row, decision), json.loads(row[-1])


def seed(item, raw):
    """An investigation seed with SPOC's ephemeris; never presented as a TOI."""
    current = state()
    placeholders = set(current.get('counts', {}).get('placeholder_columns', []))
    error = lambda key: None if key in placeholders else _value(raw, key, sentinel=True) or None
    source = next((s for s in current.get('sources', []) if s['run'] == item['run']), {})
    candidate = {'name': f'TIC {item["tic"]}.{item["planet"]:02d}', 'tic': item['tic'], 'source': 'TCE', 'disposition': 'TCE',
                 'period_days': item['period_days'], 'epoch_bjd_tdb': item['epoch_btjd'] + 2457000 if item['epoch_btjd'] is not None else None,
                 'duration_hours': item['duration_hours'] if item['duration_hours'] and item['period_days']
                 and item['duration_hours'] < 24 * item['period_days'] else None,
                 'depth_ppm': item['depth_ppm'], 'period_error_days': error('tce_period_err'),
                 'epoch_error_days': error('tce_time0bt_err'), 'duration_error_hours': error('tce_duration_err'),
                 'ra': (item.get('context', {}).get('position') or [None, None])[0],
                 'dec': (item.get('context', {}).get('position') or [None, None])[1], 'time_reference': 'BJD_TDB',
                 'provenance': {'url': source.get('url'), 'run': item['run'], 'tceid': item['tceid'],
                                'csv_sha256': source.get('sha256'), 'checked_at': current.get('loaded_at'),
                                'row_sha256': hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest(),
                                'triage_version': TRIAGE_VERSION, 'tags': item['tags'],
                                'placeholder_uncertainties': sorted(placeholders & {'tce_period_err', 'tce_time0bt_err', 'tce_duration_err'})}}
    candidate['missing'] = [field for field in ('period_days', 'epoch_bjd_tdb', 'duration_hours') if candidate[field] is None]
    return candidate


def decide(manager, owner, identifier, action, reason=None, notes=''):
    if action not in {'investigate', 'dismiss', 'reset'}:
        raise ValueError('Choose Investigate, Dismiss or Reset.')
    if action == 'dismiss' and reason not in DISMISS_REASONS:
        raise ValueError('Choose a reason.')
    if not isinstance(notes, str) or len(notes) > 2000:
        raise ValueError('Keep notes under 2,000 characters.')
    item, raw = get(owner, identifier)
    if item['status'] != 'rejected':
        raise ValueError('Already a TOI or known planet.')
    investigation = None
    if action == 'investigate':
        from .investigations import create_seeded
        investigation = create_seeded(manager, owner, seed(item, raw))
    if action == 'reset' and (item.get('decision') or {}).get('investigation_id'):
        from .investigations import withdraw
        withdraw(manager, owner, item['decision']['investigation_id'])
    with _decisions() as db:
        if action == 'reset':
            db.execute('delete from decisions where owner = ? and signal = ?', (str(owner), item['id']))
        else:
            db.execute('insert or replace into decisions values (?,?,?,?,?,?,?)',
                       (str(owner), item['id'], 'investigate' if action == 'investigate' else 'dismiss',
                        reason if action == 'dismiss' else None, notes,
                        investigation['id'] if investigation else None, time.time()))
    updated, _ = get(owner, identifier)
    return {**updated, 'investigation': investigation}


def status(owner):
    current = state()
    reviewed = {'investigate': 0, 'dismiss': 0}
    if (folder() / 'decisions.sqlite3').exists():
        with _decisions() as db:
            for decision, count in db.execute('select decision, count(*) from decisions where owner = ? group by decision', (str(owner),)):
                reviewed[decision] = count
    if current.get('state') == 'ready' and current.get('triage_version') != TRIAGE_VERSION:
        current['message'] = 'Rules changed. Reload.'
    return {**current, 'rules': RULES, 'dismiss_reasons': DISMISS_REASONS, 'reviewed': reviewed}
