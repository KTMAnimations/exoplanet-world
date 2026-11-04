#!/usr/bin/env python3
"""Known-asteroid recovery audit for automatic search on real DECam fields.

Runs the unchanged pixel pipeline (`pixels.run`, the code both automatic
runtimes execute) on fields from the shared survey plan. For every known
asteroid with a precise SkyBoT position inside each field, it then measures
the pixels at the predicted positions and decides:

  recovered   a track's measurements sit on the prediction
  too faint   fewer than four unmasked exposures reach the blind 7-sigma floor
  off image   predicted on fewer than four usable exposures (edge, mask, gap)
  missed      bright enough in four or more exposures, yet no track; the
              stage that lost it (detection, stationary rejection, linking)
              is recorded

It also reports positional residuals of recovered objects, how each track was
classified (including after JPL rechecks of ambiguous tracks), and every track
that matches no catalog object. Nothing is published.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import math
from pathlib import Path
import statistics
import sys
import time
import traceback

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.wcs.utils import skycoord_to_pixel
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/worker'))
from app.asteroids import fields, identification, jpl, known, manual_pixels, pixels, survey  # noqa: E402
from app.asteroids.archive import ArchiveError  # noqa: E402
from app.rubin.storage import atomic_json, digest, read_json  # noqa: E402

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--fields', type=int, default=24, help='fields from the newest plan page')
parser.add_argument('--older', type=int, default=12, help='additional fields from an older plan page')
parser.add_argument('--workers', type=int, default=6)
parser.add_argument('--work', type=Path, default=ROOT / 'runtime/asteroid-recovery-audit')
parser.add_argument('--output', type=Path, default=ROOT / 'docs/asteroid-recovery-audit.json')
parser.add_argument('--no-jpl', action='store_true', help='skip JPL rechecks of ambiguous tracks')
args = parser.parse_args()

PRECISE_ARCSEC = 2.0   # catalog positions good enough to test recovery
ON_TRACK_ARCSEC = 2.0
BLIND_SNR = pixels.SETTINGS['min_snr']
MIN_EXPOSURES = pixels.SETTINGS['min_exposures']


def skybot_rows(search, mjd, directory):
    """SkyBoT's full rows (with V and motion) for the cone the pipeline queries."""
    known.cone(search['ra'], search['dec'], mjd, directory)
    params = {"RA": search['ra'], "DEC": search['dec'], "SR": .25, "TIME": mjd + 2400000.5,
              "-observer": "W84", "-filter": 0, "-objFilter": "111",
              "-refsys": "EQJ2000", "-mime": "json", "-output": "all", "-from": "ExoplanetWorld"}
    rows = json.loads((Path(directory) / (digest(params) + '.json')).read_bytes())
    out = []
    for row in rows:
        coord = SkyCoord(row['RA (hms)'], row['DEC (dms)'], unit=(u.hourangle, u.deg))
        out.append({'name': row['Name'], 'number': str(row.get('Num') or ''), 'ra': float(coord.ra.deg), 'dec': float(coord.dec.deg),
                    'v': float(row['VMag (mag)']) if row.get('VMag (mag)') not in (None, '') else None, 'error_arcsec': float(row['Err (arcsec)']),
                    'rate_arcsec_hour': math.hypot(float(row.get('dRA (arcsec/h)') or 0), float(row.get('dDEC (arcsec/h)') or 0))})
    return out


def separation(a, b):
    return math.hypot(((a[0] - b[0] + 180) % 360 - 180) * math.cos(math.radians(b[1])), a[1] - b[1]) * 3600


def audit(search, directory):
    directory = Path(directory); directory.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    saved = read_json(directory / 'audit.json')
    if saved: return saved
    try:
        result = read_json(directory / 'result.json') or pixels.run(search, directory)
        atomic_json(directory / 'result.json', result)
    except ArchiveError as error:
        out = {'search': search, 'state': 'rejected', 'reason': str(error), 'seconds': time.monotonic() - started}
        atomic_json(directory / 'audit.json', out); return out
    # Same frames and detections the pipeline used; inputs are cached locally.
    rows, _ = fields.metadata(result['search'], directory / 'metadata')
    used = {f['exposure'] for f in result['field_manifest']['frames']}
    frames = [fields.load_frame(row, result['search'], directory / 'fields') for row in rows if row['obs_id'] in used]
    groups = [pixels.detect(f)[0] for f in frames]
    moving, _ = pixels.moving_sources(groups, (search['ra'], search['dec']))
    moving_ids = {s['id'] for s in moving}
    objects = {}
    for frame, group in zip(frames, groups):
        for row in skybot_rows(result['search'], frame['mjd_utc'], directory / 'known'):
            key = row['name']
            item = objects.setdefault(key, {'name': row['name'], 'number': row['number'], 'v': row['v'], 'error_arcsec': row['error_arcsec'],
                                            'rate_arcsec_hour': row['rate_arcsec_hour'], 'epochs': []})
            item['number'] = item['number'] or row['number']
            item['error_arcsec'] = max(item['error_arcsec'], row['error_arcsec'])
            x, y = skycoord_to_pixel(SkyCoord(row['ra'] * u.deg, row['dec'] * u.deg), frame['wcs'])
            x, y = float(x), float(y)
            margin = math.ceil(2 * frame['fwhm']) + 2
            inside = margin <= x < frame['data'].shape[1] - margin and margin <= y < frame['data'].shape[0] - margin
            if not inside: continue
            epoch = {'exposure': frame['id'], 'ra': row['ra'], 'dec': row['dec'], 'x': x, 'y': y}
            ix, iy = round(x), round(y)
            r = math.ceil(1.5 * frame['fwhm'])
            epoch['masked'] = bool(frame['mask'][max(iy - r, 0):iy + r + 1, max(ix - r, 0):ix + r + 1].any())
            measured, reason = manual_pixels.measure(frame, (row['ra'], row['dec']), min_snr=-1e9)
            epoch['snr'] = measured['snr'] if measured else None
            epoch['measure_failure'] = reason
            near = [s for s in group if separation((s['ra'], s['dec']), (row['ra'], row['dec'])) <= 1.5]
            best = min(near, key=lambda s: separation((s['ra'], s['dec']), (row['ra'], row['dec'])), default=None)
            epoch['detected'] = bool(best)
            epoch['moving'] = bool(best and best['id'] in moving_ids)
            item['epochs'].append(epoch)
    # A star under the predicted position inflates the forced SNR. Measure the
    # same sky position in the exposure where the asteroid is farthest away.
    by_id = {f['id']: f for f in frames}
    for item in objects.values():
        for epoch in item['epochs']:
            away = [(separation((e['ra'], e['dec']), (epoch['ra'], epoch['dec'])), e['exposure']) for e in item['epochs']]
            distance, exposure = max(away, default=(0, None))
            epoch['background_snr'] = None
            if exposure and distance >= 3 * by_id[exposure]['fwhm'] * .263:
                star, _ = manual_pixels.measure(by_id[exposure], (epoch['ra'], epoch['dec']), min_snr=-1e9)
                epoch['background_snr'] = star['snr'] if star else None
            epoch['blended'] = epoch['background_snr'] is not None and epoch['background_snr'] >= 5
    tracks = result['tracks']
    report = []
    for item in objects.values():
        epochs = item['epochs']
        usable = [e for e in epochs if not e['masked'] and e['snr'] is not None]
        bright = [e for e in usable if e['snr'] >= BLIND_SNR and not e['blended']]
        entry = {k: item[k] for k in ('name', 'number', 'v', 'error_arcsec', 'rate_arcsec_hour')}
        entry.update(on_image=len(epochs), usable=len(usable), bright=len(bright), blended=sum(e['blended'] for e in usable),
                     detected=sum(e['detected'] for e in epochs), moving=sum(e['moving'] for e in epochs),
                     median_snr=statistics.median([e['snr'] for e in usable]) if usable else None)
        if not epochs: continue
        by_exposure = {e['exposure']: e for e in epochs}
        # Closest track with three or more on-track points; a huge catalog
        # uncertainty must not let one object claim another object's track.
        best_track, best_hits, offsets = None, 0, []
        tolerance = ON_TRACK_ARCSEC + min(item['error_arcsec'], PRECISE_ARCSEC)
        for track in tracks:
            hits = [separation((o['ra'], o['dec']), (by_exposure[o['exposure']]['ra'], by_exposure[o['exposure']]['dec']))
                    for o in track['observations'] if o['exposure'] in by_exposure]
            close = [h for h in hits if h <= tolerance]
            if len(close) >= 3 and (not offsets or statistics.median(close) < statistics.median(offsets)):
                best_track, best_hits, offsets = track, len(close), close
        if best_track and best_hits >= 3:
            resolved = identification.resolve(dict(best_track))
            entry.update(outcome='recovered', track=best_track['id'], track_observations=len(best_track['observations']),
                         status=best_track['catalog_status'], status_current_rules=resolved['catalog_status'],
                         catalog_id=resolved.get('catalog_id'), max_offset_arcsec=max(offsets))
        elif item['error_arcsec'] > PRECISE_ARCSEC:
            entry['outcome'] = 'imprecise'
        elif len(usable) < MIN_EXPOSURES:
            entry['outcome'] = 'off_image'
        elif len(bright) < MIN_EXPOSURES:
            entry['outcome'] = 'too_faint' if len([e for e in usable if e['snr'] >= BLIND_SNR]) < MIN_EXPOSURES else 'blended'
        else:
            # Bright enough: find the stage that lost it.
            stage = ('detection' if entry['detected'] < MIN_EXPOSURES else
                     'stationary_rejection' if entry['moving'] < MIN_EXPOSURES else
                     'rate_limits' if not (pixels.LIMITS.min_rate <= item['rate_arcsec_hour'] <= pixels.LIMITS.max_rate) else 'linking')
            entry.update(outcome='missed', stage=stage,
                         epochs=[{k: e[k] for k in ('exposure', 'snr', 'background_snr', 'masked', 'detected', 'moving', 'measure_failure', 'x', 'y')} for e in epochs])
        report.append(entry)
    explained = {o.get('track') for o in report if o.get('outcome') == 'recovered'}
    extra = []
    for track in tracks:
        if track['id'] in explained: continue
        resolved = identification.resolve(dict(track))
        item = {'track': track['id'], 'status': track['catalog_status'], 'status_current_rules': resolved['catalog_status'],
                'observations': len(track['observations']), 'rate_arcsec_hour': track.get('rate_arcsec_hour'),
                'median_snr': statistics.median(o['snr'] for o in track['observations']),
                'rms_arcsec': track.get('rms_arcsec'), 'summary': (resolved.get('known_object_check') or {}).get('summary'),
                'positions': [[o['ra'], o['dec'], o['mjd_utc']] for o in track['observations']]}
        if resolved['catalog_status'] == 'ambiguous' and not args.no_jpl:
            try:
                evidence = jpl.check(track)
                final = identification.resolve({**track, 'catalog_status': 'ambiguous', 'jpl_check': evidence})
                item.update(status_after_jpl=final['catalog_status'], jpl_summary=final['known_object_check'].get('summary'),
                            catalog_id_after_jpl=final.get('catalog_id'))
            except Exception as error:  # Keep the record; a failed lookup is not a verdict.
                item['jpl_error'] = str(error)[:300]
        extra.append(item)
    out = {'search': result['search'], 'state': 'searched', 'detections': result['detections'], 'tracks': len(tracks),
           'exposures': len(frames), 'fwhm_px': statistics.median(f['fwhm'] for f in frames),
           'objects': report, 'unexplained_tracks': extra, 'seconds': time.monotonic() - started}
    atomic_json(directory / 'audit.json', out)
    return out


def worker(search, directory):
    try:
        return audit(search, directory)
    except Exception as error:
        return {'search': search, 'state': 'error', 'reason': f'{type(error).__name__}: {error}', 'trace': traceback.format_exc()[-2000:]}


def plan():
    saved = read_json(args.work / 'plan.json')
    if saved: return saved
    first = survey.plan(args.work / 'planning')
    chosen = first['fields'][:args.fields]
    if args.older:
        older = survey.plan(args.work / 'planning', before=first.get('inventory_cursor'))
        # Spread across the older page rather than taking one pointing's neighbours.
        step = max(1, len(older['fields']) // args.older)
        chosen += older['fields'][::step][:args.older]
    atomic_json(args.work / 'plan.json', chosen)
    return chosen


def summarize(results):
    objects = [o for r in results if r['state'] == 'searched' for o in r['objects']]
    precise = [o for o in objects if o['outcome'] != 'imprecise']
    count = lambda name: sum(o['outcome'] == name for o in precise)
    detectable = [o for o in precise if o['outcome'] in {'recovered', 'missed'}]
    bins = {}
    for o in precise:
        if o['v'] is None: continue
        b = f"{math.floor(o['v'])}–{math.floor(o['v']) + 1}"
        bins.setdefault(b, {'objects': 0, 'recovered': 0, 'too_faint': 0, 'blended': 0, 'missed': 0, 'off_image': 0})
        bins[b]['objects'] += 1; bins[b][o['outcome']] = bins[b].get(o['outcome'], 0) + 1
    recovered = [o for o in precise if o['outcome'] == 'recovered']
    statuses = {}
    for o in recovered: statuses[o['status_current_rules']] = statuses.get(o['status_current_rules'], 0) + 1
    extra = [t for r in results if r['state'] == 'searched' for t in r['unexplained_tracks']]
    return {'fields': len(results), 'searched': sum(r['state'] == 'searched' for r in results),
            'rejected': [{'search': r['search'], 'reason': r['reason']} for r in results if r['state'] != 'searched'],
            'known_objects_on_image': len(precise), 'imprecise_catalog_positions': len(objects) - len(precise),
            'recovered': count('recovered'), 'missed': count('missed'), 'too_faint': count('too_faint'), 'blended': count('blended'), 'off_image': count('off_image'),
            'recall_when_detectable': len([o for o in detectable if o['outcome'] == 'recovered']) / len(detectable) if detectable else None,
            'missed_by_stage': {s: sum(o.get('stage') == s for o in precise) for s in ('detection', 'stationary_rejection', 'rate_limits', 'linking')},
            'by_v_magnitude': dict(sorted(bins.items())),
            'recovered_status_current_rules': statuses,
            'recovered_max_offset_arcsec_p95': float(np.percentile([o['max_offset_arcsec'] for o in recovered], 95)) if recovered else None,
            'unexplained_tracks': len(extra),
            'unexplained_by_status': {s: sum(t.get('status_after_jpl', t['status_current_rules']) == s for t in extra)
                                      for s in ('unmatched', 'ambiguous', 'catalog_match', 'unchecked')}}


def main():
    args.work.mkdir(parents=True, exist_ok=True)
    searches = plan()
    print(f'Auditing {len(searches)} fields with {args.workers} workers…', flush=True)
    results = []
    with ProcessPoolExecutor(args.workers) as pool:
        futures = {pool.submit(worker, s, args.work / f'field-{i:03d}'): s for i, s in enumerate(searches)}
        for future in as_completed(futures):
            r = future.result(); results.append(r)
            line = r.get('reason', '')[:90] if r['state'] != 'searched' else \
                f"{sum(o['outcome'] == 'recovered' for o in r['objects'])} recovered, {sum(o['outcome'] == 'missed' for o in r['objects'])} missed, {len(r['unexplained_tracks'])} other tracks"
            print(f"[{len(results)}/{len(searches)}] {r['search']['date']} {r['search']['ra']:.3f} {r['search']['dec']:.3f}: {r['state']} {line}", flush=True)
    results.sort(key=lambda r: (r['search']['date'], r['search']['ra'], r['search']['dec']))
    report = {'created_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'method': pixels.VERSION,
              'rules': {'precise_arcsec': PRECISE_ARCSEC, 'on_track_arcsec': ON_TRACK_ARCSEC, 'blind_snr': BLIND_SNR, 'min_exposures': MIN_EXPOSURES},
              'summary': summarize(results), 'fields': results}
    args.output.write_text(json.dumps(report, indent=1) + '\n')
    print(json.dumps(report['summary'], indent=1))


if __name__ == '__main__':
    main()
