"""Reviewer measurements on ZTF cutouts and the finding they become."""
import re
from pathlib import Path

from . import ztf
from .archive import ArchiveError
from ..rubin.storage import atomic_json, now, read_json

IMAGE = re.compile(r'[A-Za-z0-9_]{1,60}')


def _result(path):
    result = read_json(path / 'result.json')
    if not result or 'images' not in result: raise ArchiveError('This ZTF search has not finished')
    return result


def image(path, identity):
    if not IMAGE.fullmatch(identity): raise ArchiveError('Image not found')
    found = next((i for i in _result(path)['images'] if i['id'] == identity), None)
    if not found or not found.get('available'): raise ArchiveError('Image not found')
    return found


def measurements(path):
    return read_json(path / 'ztf' / 'measurements.json', {})


def preview(path, identity):
    image(path, identity)
    file = path / 'ztf' / 'previews' / f'{identity}.png'
    if not file.is_file() or file.is_symlink(): raise ArchiveError('Preview not found')
    return file


def measure(path, identity, x, y):
    if not (0 <= x <= 1 and 0 <= y <= 1): raise ArchiveError('Mark inside the image')
    found = image(path, identity)
    loaded = ztf.frame(found, path / 'ztf' / 'fits')
    observation = ztf.measure(found, loaded, x, y)
    saved = measurements(path); saved[identity] = {**observation, 'marked': {'x': x, 'y': y}, 'measured_at': now()}
    atomic_json(path / 'ztf' / 'measurements.json', saved)
    return saved


def skip(path, identity):
    image(path, identity)
    saved = measurements(path); saved[identity] = {'skipped': True, 'measured_at': now()}
    atomic_json(path / 'ztf' / 'measurements.json', saved)
    return saved


def finish(path, observer_code, reviewer_id):
    """Turn the measured images into one identified finding; nothing is submitted."""
    result = _result(path)
    observations = [m for m in measurements(path).values() if not m.get('skipped')]
    if len(observations) < 2: raise ArchiveError('Measure the object in at least two images first')
    track = ztf.track(result['designation'], [{k: v for k, v in o.items() if k not in {'marked', 'measured_at'}} for o in observations], path / 'ztf')
    first = track['observations'][0]; stamp = now()
    folder = path / 'ztf-findings'; folder.mkdir(parents=True, exist_ok=True)
    previous = read_json(folder / f"{track['id']}.json")
    record = {'id': track['id'], 'kind': 'ztf', 'job_id': path.name, 'designation': result['designation'], 'decision': 'keep', 'observer_code': observer_code, 'reviewer_id': reviewer_id,
              'created_at': (previous or {}).get('created_at', stamp), 'updated_at': stamp, 'state': 'ready', 'marks': [], 'target': track['target'], 'source': 'ZTF', 'station': ztf.STATION,
              'search': {'date': first['date_utc'][:10], 'ra': first['ra'], 'dec': first['dec']},
              'result': {'track': track, 'validation': 'Server-side centroid on IRSA ZTF cutouts at reviewer-marked positions; identity from SkyBoT at Palomar.'}}
    atomic_json(folder / f"{track['id']}.json", record)
    return record
