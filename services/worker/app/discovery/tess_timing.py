"""Refresh the published source check's SPICE inputs from TESS mission data."""
from datetime import datetime, timedelta
import hashlib
import os
import re
import shutil
import tempfile

from .archive import ArchiveError, atomic_json, cached_json, request_bytes, root

MODELS = 'https://archive.stsci.edu/missions/tess/models/'
DEFINITIVE = re.compile(r'TESS_EPH_DEF_(\d{7})_(\d{2})[.]bsp')


def select_kernels(names, first, last):
    # Dates identify deliveries, not coverage. Use a generous window around
    # the cadences; SPICE must still verify every cadence after loading them.
    start, end = first - timedelta(days=14), last + timedelta(days=14)
    selected = {}
    for name in names:
        match = DEFINITIVE.fullmatch(name)
        if not match:
            continue
        stamp, revision = match.groups()
        try:
            date = datetime.strptime(stamp, '%Y%j').date()
        except ValueError:
            continue
        if start <= date <= end and (stamp not in selected or revision > selected[stamp][0]):
            selected[stamp] = (revision, name)
    return [selected[stamp][1] for stamp in sorted(selected)]


def shared_kernel(name, retained):
    """One download of a mission ephemeris file, hard-linked into each report's evidence.

    Every investigation needs the same definitive kernels; downloading them per
    report exceeded its 12 MB budget on a second sector. Returns the evidence path
    and the bytes freshly downloaded (0 when cached)."""
    cache = root() / 'cache' / 'tess-kernels'
    cache.mkdir(parents=True, exist_ok=True)
    source, fresh = cache / name, 0
    if not source.exists():
        content = request_bytes(MODELS + name, max_bytes=4 * 1024**2)
        fd, temporary = tempfile.mkstemp(dir=cache, prefix='.download-')
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
        os.replace(temporary, source)
        fresh = len(content)
    destination = retained / name
    if not destination.exists():
        try:
            os.link(source, destination)
        except OSError:
            shutil.copyfile(source, destination)
    return destination, fresh


def load_current_kernels(retained, spacecraft_jd, downloads):
    import numpy as np
    import spiceypy as spice
    from astropy.time import Time

    dates = np.asarray(spacecraft_jd)
    dates = dates[np.isfinite(dates)]
    if not len(dates):
        raise ArchiveError('No valid TESS image times.')
    first, last = (Time(float(value), format='jd', scale='tdb').utc.to_datetime().date() for value in (dates.min(), dates.max()))
    names = cached_json('tess-definitive-kernels-v1', 86400, lambda: re.findall(
        r'href="(TESS_EPH_DEF_\d{7}_\d{2}[.]bsp)"', request_bytes(MODELS, max_bytes=1024**2).decode('utf-8')))
    selected = select_kernels(names, first, last)
    if not selected or len(selected) > 32:
        raise ArchiveError('Definitive TESS timing data is unavailable for these dates.')
    # Match transit-diffImage's time-to-ET convention, then stop downloading
    # once definitive kernels cover every requested cadence.
    et = np.asarray(spice.str2et(Time(dates, format='jd', scale='utc').iso))
    covered = np.zeros(len(et), dtype=bool)
    total = 0
    for name in reversed(selected):
        destination, fresh = shared_kernel(name, retained)
        total += fresh
        # Fresh transfer only; a 55-day sector spans up to 26 MiB of daily kernels.
        if total > 32 * 1024**2:
            raise ArchiveError('TESS timing files exceed the investigation budget.')
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
        # Reject a wrong/corrupt kernel before loading; no predicted orbit or
        # replacement time correction is substituted for missing definitive data.
        coverage = list(spice.spkcov(str(destination), -95))
        if not coverage:
            raise ArchiveError('TESS timing file has no spacecraft coverage.')
        spice.furnsh(str(destination))
        for begin, end in zip(coverage[::2], coverage[1::2]):
            covered |= (et >= begin) & (et <= end)
        entry = {'file': str(destination.relative_to(retained.parent)), 'url': MODELS + name,
                 'sha256': digest, 'coverage_et': coverage, 'type': 'TESS definitive orbit ephemeris'}
        if not any(d.get('file') == entry['file'] for d in downloads):
            downloads.append(entry)
        atomic_json(retained / 'downloads.json', downloads)
        if covered.all():
            return
    raise ArchiveError('Definitive TESS timing coverage is incomplete.')
