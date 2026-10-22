"""Portable review and WCS state, validated against the original FITS sequence."""
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from pydantic import TypeAdapter

from .color_camera import color_review
from .frame_exclusions import load_exclusions, save_exclusions, normalize_exclusions
from .models import PlanetName
from .reference_context import review_revision

MAX_STATE_BYTES = 4 * 1024**2
FRAME_KEYS = ('path', 'width', 'height', 'observed_at')


def read_review(root):
    return color_review(root / 'dataset', json.loads((root / 'observation-review.json').read_text()))


def frame_map(old, current):
    if not isinstance(old, list) or not 0 < len(old) == len(current) <= 10000:
        raise ValueError('The observation frames changed. Reopen the review before switching execution.')
    by_path = {frame['path']: frame for frame in current}
    suffixes = {}
    for frame in current:
        parts = frame['path'].split('/')
        for index in range(1, len(parts)):
            suffixes.setdefault('/'.join(parts[index:]), []).append(frame)
    mapping, used = {}, set()
    for frame in old:
        if not isinstance(frame, dict):
            raise ValueError('Invalid transferred frame identity.')
        path = frame.get('path')
        if not isinstance(path, str) or path in mapping or path.startswith('/') or '..' in Path(path).parts:
            raise ValueError('Invalid transferred frame identity.')
        same = lambda candidate: all(candidate.get(key) == frame.get(key) for key in FRAME_KEYS[1:])
        exact = by_path.get(path)
        candidates = {item['path']: item for item in suffixes.get(path, [])}
        parts = path.split('/')
        for index in range(1, len(parts)):
            suffix = '/'.join(parts[index:])
            for candidate in [by_path.get(suffix), *suffixes.get(suffix, [])]:
                if candidate:
                    candidates[candidate['path']] = candidate
        matches = [exact] if exact and same(exact) else [item for item in candidates.values() if same(item)]
        if len(matches) != 1 or matches[0]['path'] in used:
            raise ValueError('The transferred frame identity is ambiguous or changed.')
        mapping[path] = matches[0]['path']; used.add(matches[0]['path'])
    return mapping


def checked_wcs(solution, frame):
    text = solution.get('wcs_header')
    if (not isinstance(text, str) or not 0 < len(text) <= 262144
            or hashlib.sha256(text.encode()).hexdigest() != solution.get('wcs_sha256')
            or (solution.get('width'), solution.get('height')) != (frame['width'], frame['height'])):
        raise ValueError('The transferred plate solution does not match its frame.')
    header = fits.Header.fromstring(text)
    wcs = WCS(header, fix=False).celestial
    if (not wcs.has_celestial or not np.isfinite(wcs.pixel_scale_matrix).all()
            or abs(np.linalg.det(wcs.pixel_scale_matrix)) < 1e-20):
        raise ValueError('The transferred plate solution has invalid sky coordinates.')
    points = np.array([[0., 0.], [frame['width']-1., frame['height']-1.], [(frame['width']-1)/2, (frame['height']-1)/2]])
    sky = wcs.all_pix2world(points, 0)
    recovered = wcs.all_world2pix(sky, 0)
    if not np.isfinite(sky).all() or not np.isfinite(recovered).all() or not np.allclose(points, recovered, atol=.05, rtol=0):
        raise ValueError('The transferred plate solution changes pixel coordinates.')
    return header


def write_json(path, value):
    temporary = path.with_suffix(f'.{uuid4().hex}.tmp')
    try:
        temporary.write_text(json.dumps(value, allow_nan=False)); temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def export_workspace(root):
    review = read_review(root)
    revision = review_revision(review)
    frames = {frame['path']: frame for frame in review['frames']}
    solutions = []
    for path in sorted([*root.glob('browser-wcs-*.json'), *root.glob('plate-solve-*.json')], key=lambda item: item.stat().st_mtime, reverse=True):
        if len(solutions) >= 8:
            break
        try:
            saved = json.loads(path.read_text())
            if saved.get('state') != 'succeeded' or saved.get('frame_review_revision') != revision or saved.get('reference_file') not in frames:
                continue
            text = saved.get('wcs_header')
            if path.with_suffix('.fits').is_file():
                text = fits.getheader(path.with_suffix('.fits')).tostring()
            if not text:
                continue
            safe = {key: saved[key] for key in ('reference_file', 'frame_review_revision', 'planet_name', 'solver', 'calibrated', 'width', 'height', 'geometry_preserved', 'markers', 'chart_projection_version', 'catalog_state') if key in saved}
            safe.update(state='succeeded', wcs_header=text, wcs_sha256=hashlib.sha256(text.encode()).hexdigest())
            checked_wcs(safe, frames[safe['reference_file']])
            if not any(item['reference_file'] == safe['reference_file'] and item.get('calibrated', False) == safe.get('calibrated', False) for item in solutions):
                solutions.append(safe)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return {'version': 1, 'revision': revision, 'frames': [{key: frame.get(key) for key in FRAME_KEYS} for frame in review['frames']],
            'excluded_frames': load_exclusions(root, review, revision), 'solutions': solutions}


def import_workspace(root, transfer, *, browser=False):
    if not isinstance(transfer, dict) or transfer.get('version') != 1 or len(json.dumps(transfer)) > MAX_STATE_BYTES:
        raise ValueError('Invalid workspace transfer.')
    review = read_review(root)
    mapping = frame_map(transfer.get('frames'), review['frames'])
    revision = review_revision(review)
    excluded = transfer.get('excluded_frames', [])
    if not isinstance(excluded, list) or any(not isinstance(path, str) or path not in mapping for path in excluded):
        raise ValueError('Transferred exclusions must belong to this observation.')
    excluded = normalize_exclusions(review, [mapping[path] for path in excluded])
    solutions = transfer.get('solutions', [])
    if not isinstance(solutions, list) or len(solutions) > 8:
        raise ValueError('Too many transferred plate solutions.')
    prepared = []
    for solution in solutions:
        if not isinstance(solution, dict) or solution.get('geometry_preserved') is not True:
            raise ValueError('The transferred plate solution must preserve the original pixel coordinates.')
        path = mapping.get(solution.get('reference_file'))
        frame = next((item for item in review['frames'] if item['path'] == path), None)
        if frame is None or frame.get('error') or solution.get('state') != 'succeeded':
            raise ValueError('The transferred plate solution has no matching readable frame.')
        header = checked_wcs(solution, frame)
        planet = TypeAdapter(PlanetName).validate_python(solution.get('planet_name'))
        if solution.get('solver') not in ('header', 'astap', 'astrometry.net', 'local-astrometry.net', 'gaia-pattern'):
            raise ValueError('Unknown transferred plate solver.')
        calibrated = solution.get('calibrated', False)
        if not isinstance(calibrated, bool):
            raise ValueError('Invalid transferred calibration choice.')
        safe = {key: solution[key] for key in ('solver', 'width', 'height', 'wcs_header', 'wcs_sha256')}
        safe.update(state='succeeded', reference_file=path, frame_review_revision=revision, planet_name=planet,
                    calibrated=calibrated, geometry_preserved=True, markers=[], chart_projection_version=0, catalog_state='pending',
                    message='Plate solution restored. Loading catalog positions…')
        # Identification guides are regenerated from the validated WCS, not accepted as uploaded scientific identifications.
        prepared.append((safe, header))
    save_exclusions(root, review, revision, excluded)
    for safe, header in prepared:
        if browser:
            identity = [safe['reference_file'], revision, safe['calibrated']]
            path = root / f'browser-wcs-{hashlib.sha256(json.dumps(identity).encode()).hexdigest()}.json'
        else:
            identity = [safe['reference_file'], revision]
            path = root / f'plate-solve-{hashlib.sha256(json.dumps(identity).encode()).hexdigest()}.json'
            header['IMAGEW'], header['IMAGEH'] = safe['width'], safe['height']
            temporary = path.with_suffix(f'.{uuid4().hex}.fits')
            try:
                fits.PrimaryHDU(header=header).writeto(temporary)
                temporary.replace(path.with_suffix('.fits'))
            finally:
                temporary.unlink(missing_ok=True)
        write_json(path, safe)
        if browser:
            # Raw and calibrated identification images retain identical geometry.
            identity = [safe['reference_file'], revision, not safe['calibrated']]
            other = root / f'browser-wcs-{hashlib.sha256(json.dumps(identity).encode()).hexdigest()}.json'
            write_json(other, {**safe, 'calibrated': not safe['calibrated']})
    return {'revision': revision, 'excluded_frames': excluded, 'solutions': len(prepared)}
