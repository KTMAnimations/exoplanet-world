"""Decide catalog identity from the per-exposure evidence gathered by known.py.

known.py is versioned with the pixel search, so identity rules live here: changing
them must not reopen completed fields. Saved evidence can be re-read at any time.
"""
import math
import re

from . import known

CLOSE_ARCSEC = 2.0
PRECISE_ARCSEC = 2.0
MOTION_ARCSEC = 1.0
LOST_ARCSEC = 3600.0  # a 3-sigma orbit over 1 degree cannot be tested against one night
NEAR_ARCSEC = 30.0
# A prediction this close at every exposure derives from these observations, however
# uncertain the catalog calls the orbit; short-arc discoveries carry degree-scale errors.
TIGHT_ARCSEC = 0.5


def label(identity, name):
    return name if identity == name else f'({identity}) {name}'


def _motion_residual(observations, rows):
    # Orbit error shifts a prediction almost equally across one short tracklet.
    # Predictions use each exposure's midpoint, so a drifting offset means the
    # object moves differently from the measured track.
    offsets = [((o['ra'] - rows[o['exposure']]['ra'] + 180) % 360 - 180) * math.cos(math.radians(o['dec'])) * 3600
               for o in observations if o['exposure'] in rows], \
              [(o['dec'] - rows[o['exposure']]['dec']) * 3600 for o in observations if o['exposure'] in rows]
    if not offsets[0]: return None
    mean = [sum(axis) / len(axis) for axis in offsets]
    return max(math.hypot(x - mean[0], y - mean[1]) for x, y in zip(*offsets))


def identities(observations, matches):
    grouped = {}
    for row in matches: grouped.setdefault(row['id'], {})[row['exposure']] = row
    result = []
    for identity, rows in grouped.items():
        separation = max(r['separation_arcsec'] for r in rows.values())
        uncertainty = max(r['uncertainty_arcsec'] for r in rows.values())
        residual = _motion_residual(observations, rows)
        close = any(r['separation_arcsec'] <= CLOSE_ARCSEC for r in rows.values())
        complete = all(o['exposure'] in rows for o in observations)
        fits = complete and residual <= MOTION_ARCSEC and (separation <= CLOSE_ARCSEC and uncertainty <= PRECISE_ARCSEC or separation <= TIGHT_ARCSEC)
        result.append({'id': identity, 'name': next(iter(rows.values()))['name'], 'exposures': len(rows),
                       'max_separation_arcsec': separation, 'max_uncertainty_arcsec': uncertainty, 'motion_residual_arcsec': residual,
                       'result': 'match' if fits else 'close' if close else 'uncertain' if uncertainty > PRECISE_ARCSEC else 'distant'})
    return sorted(result, key=lambda item: (item['result'] != 'match', item['max_separation_arcsec']))


def _unresolved(items, total):
    close = [i for i in items if i['result'] in {'match', 'close'}]
    if len(close) > 1:
        return f"{len(close)} catalog objects pass within {CLOSE_ARCSEC:.0f}″ of this track: {', '.join(i['name'] for i in close[:3])}."
    if close:
        item = close[0]
        if item['exposures'] < total:
            return f"{item['name']} passes within {CLOSE_ARCSEC:.0f}″ but was predicted at only {item['exposures']} of {total} exposures."
        if item['max_separation_arcsec'] > CLOSE_ARCSEC:
            return f"{item['name']} passes within {CLOSE_ARCSEC:.0f}″ at some exposures but is {item['max_separation_arcsec']:.1f}″ away at others."
        if item['max_uncertainty_arcsec'] > PRECISE_ARCSEC:
            return f"{item['name']} is within {CLOSE_ARCSEC:.0f}″, but its catalog position is only known to {item['max_uncertainty_arcsec']:.1f}″ and the agreement is looser than {TIGHT_ARCSEC}″."
        return f"{item['name']} is within {CLOSE_ARCSEC:.0f}″, but its predicted motion differs from this track by {item['motion_residual_arcsec']:.1f}″."
    names = ', '.join(i['name'] for i in items[:3])
    return f"No catalog object passes within {CLOSE_ARCSEC:.0f}″. These orbits are too uncertain to rule out: {names}. This is not a confirmed new asteroid."


def _targeted(track, items, total):
    """A reviewer measured a named prediction: accept it inside its own quoted uncertainty."""
    target = next((i for i in items if i['id'] == str(track.get('target'))), None)
    if not target or target['exposures'] < total or target['motion_residual_arcsec'] is None: return None
    if target['max_separation_arcsec'] > max(target['max_uncertainty_arcsec'], CLOSE_ARCSEC) or target['motion_residual_arcsec'] > 3 * MOTION_ARCSEC: return None
    if any(i is not target and i['result'] in {'match', 'close'} for i in items): return None
    return target


def _same(field_name, item):
    return any(re.search(rf'(?<!\w){re.escape(value)}(?!\w)', field_name) for value in (item['id'], item['name']))


def _jpl(items, observations, check):
    """Decide with JPL's current orbits: (match, item, verdicts), (cleared, None, verdicts) or None."""
    from .jpl import verdict
    if (check or {}).get('state') != 'complete': return None
    verdicts = verdict(observations, check, LOST_ARCSEC, CLOSE_ARCSEC, PRECISE_ARCSEC)
    for i in items:
        if i['id'] in verdicts: i['jpl'] = verdicts[i['id']]  # Shown beside SkyBoT's view of the same orbit.
    if any(i['result'] == 'match' for i in items): return None
    results = {i['id']: verdicts.get(i['id'], {}).get('result', 'possible') for i in items if i['result'] in {'uncertain', 'close'}}
    matches = [i for i in items if results.get(i['id']) == 'match']
    if 'possible' in results.values() or len(matches) > 1: return None
    # A nearby object counts unless its current orbit was already tested above.
    settled = [i for i in items if results.get(i['id']) in {'ruled_out', 'match'}]
    if any(o['separation_arcsec'] <= NEAR_ARCSEC and not any(_same(o['name'], i) for i in settled) for o in check['field']['objects']): return None
    return ('match', matches[0], verdicts) if matches else ('cleared', None, verdicts)


def _cleared_summary(items, verdicts):
    names = lambda result: [i['name'] for i in items if verdicts.get(i['id'], {}).get('result') == result]
    ruled, lost = names('ruled_out'), names('lost')
    parts = [f"JPL's current orbits rule out {', '.join(ruled[:3])}{f' and {len(ruled) - 3} more' if len(ruled) > 3 else ''}"] if ruled else []
    if lost: parts.append(f"{', '.join(lost[:3])} {'has a lost orbit' if len(lost) == 1 else 'have lost orbits'} (position unknown by over 1°)")
    return '; '.join(parts + [f"JPL lists no known object within {NEAR_ARCSEC:.0f}″. This is not a confirmed new asteroid."])


def resolve(track):
    """Return the track with a definite identity whenever the evidence gives one."""
    check = track.get('known_object_check') or {}
    if track.get('catalog_status') not in {'ambiguous', 'catalog_match'} or check.get('state') != 'complete': return track
    total = len(track['observations'])
    items = identities(track['observations'], check.get('matches', []))
    targeted = _targeted(track, items, total) if track.get('target') else None
    if targeted:
        targeted['result'] = 'target'; name = label(targeted['id'], targeted['name'])
        summary = (f"Measured as the predicted {name}: within its {targeted['max_uncertainty_arcsec']:.0f}″ catalog uncertainty at {total} of {total} exposures "
                   f"(largest offset {targeted['max_separation_arcsec']:.1f}″), motion agreeing within {targeted['motion_residual_arcsec']:.2f}″. Provisional until the MPC fits the orbit.")
        return {**track, 'catalog_status': 'catalog_match', 'catalog_id': targeted['id'], 'catalog_name': name,
                'known_object_check': {**check, 'identities': items, 'summary': summary}}
    fitting = [i for i in items if i['result'] == 'match']
    # A lost orbit may formally reach this position, but it does not compete with
    # a precise prediction that fits every exposure. A second close object does.
    if len(fitting) == 1 and not any(i['result'] == 'close' for i in items):
        item = fitting[0]; name = label(item['id'], item['name'])
        summary = (f"Matches {name} at {total} of {total} exposures. Largest separation {item['max_separation_arcsec']:.2f}″; "
                   f"predicted motion agrees within {item['motion_residual_arcsec']:.2f}″.")
        return {**track, 'catalog_status': 'catalog_match', 'catalog_id': item['id'], 'catalog_name': name,
                'known_object_check': {**check, 'identities': items, 'summary': summary}}
    # SkyBoT keeps orbits it cannot rule out; current JPL orbits often settle them.
    decided = _jpl(items, track['observations'], track.get('jpl_check'))
    if decided and decided[0] == 'match':
        item = decided[1]; name = label(item['id'], item['name']); found = decided[2][item['id']]
        summary = (f"Matches {name} on JPL's current orbit: within {found['max_separation_arcsec']:.2f}″ at the first and last exposures "
                   f"(3-sigma {found['sigma3_arcsec']:.2f}″). SkyBoT's orbit for it was too uncertain to decide.")
        return {**track, 'catalog_status': 'catalog_match', 'catalog_id': item['id'], 'catalog_name': name,
                'known_object_check': {**check, 'identities': items, 'summary': summary}}
    if decided:
        return {**track, 'catalog_status': 'unmatched', 'catalog_id': None, 'catalog_name': None,
                'known_object_check': {**check, 'identities': items, 'summary': _cleared_summary(items, decided[2])}}
    return {**track, 'catalog_status': 'ambiguous', 'catalog_id': None, 'catalog_name': None,
            'known_object_check': {**check, 'identities': items, 'summary': _unresolved(items, total)}}


def classify(observations, catalogs, target=None):
    checked = known.classify(observations, catalogs)
    return {k: v for k, v in resolve({**checked, 'observations': observations, 'target': target}).items() if k != 'observations'}
