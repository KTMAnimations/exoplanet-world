"""Pooled connections and host-wide request limits across discovery workers."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
from threading import local
import time

import requests

_sessions = local()


def session():
    if getattr(_sessions, 'pid', None) != os.getpid():
        _sessions.client = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=4, max_retries=0)
        _sessions.client.mount('https://', adapter)
        _sessions.pid = os.getpid()
    return _sessions.client


@contextmanager
def file_lock(key, *, timeout=120):
    """OS releases locks after crashes; never remove lock inodes while in use."""
    import fcntl
    from .archive import root, ArchiveError
    directory = root() / 'locks'
    directory.mkdir(exist_ok=True)
    path = directory / (hashlib.sha256(key.encode()).hexdigest() + '.lock')
    with path.open('a+b') as stream:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ArchiveError('Waiting for another discovery request; retry shortly.')
                time.sleep(.05)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


@contextmanager
def global_slot(timeout=120):
    import fcntl
    from .archive import root, ArchiveError
    directory = root() / 'locks'
    directory.mkdir(exist_ok=True)
    count = max(1, min(8, int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_NETWORK_SLOTS', os.environ.get('EXORELAY_DISCOVERY_NETWORK_SLOTS', '2')))))
    deadline = time.monotonic() + timeout
    acquired = None
    try:
        while acquired is None:
            for number in range(count):
                stream = (directory / f'network-{number}.lock').open('a+b')
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = stream
                    break
                except BlockingIOError:
                    stream.close()
            if acquired is None:
                if time.monotonic() >= deadline:
                    raise ArchiveError('The archive request budget is busy. Retry shortly.')
                time.sleep(.05)
        yield
    finally:
        if acquired:
            fcntl.flock(acquired, fcntl.LOCK_UN)
            acquired.close()


def public_cloud_url(uri):
    """Only official, fixed TESS public buckets; never accept arbitrary URLs."""
    import re
    # These archive HLSP URIs preserve their relative key in the public bucket.
    # Validate the complete structure rather than accepting arbitrary paths.
    hlsp = uri.removeprefix('mast:HLSP/')
    if uri.startswith('mast:HLSP/') and (
        re.fullmatch(r'qlp/s\d{4}/(?:\d{4}/){4}hlsp_qlp_tess_ffi_s\d{4}-\d{16}_tess_v\d+_llc[.]fits', hlsp)
        or re.fullmatch(r'tess-spoc/s\d{4}/target/(?:\d{4}/){4}hlsp_tess-spoc_tess_phot_\d{16}-s\d{4}_tess_v\d+_lc[.]fits', hlsp)
    ):
        return 'https://stpubdata.s3.amazonaws.com/mast/hlsp/' + hlsp
    if uri.startswith('mast:TESS/product/'):
        name = uri.removeprefix('mast:TESS/product/')
        match = re.fullmatch(r'tess(\d{13})-s(\d{4})-(\d{16})-(\d{4})-s_lc[.]fits', name)
        if match:
            _, sector, tic, _ = match.groups()
            parts = '/'.join(tic[i:i + 4] for i in range(0, 16, 4))
            return f'https://stpubdata.s3.amazonaws.com/tess/public/tid/s{sector}/{parts}/{name}'
    return None
