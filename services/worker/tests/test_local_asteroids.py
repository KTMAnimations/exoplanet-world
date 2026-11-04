"""The helper's automatic asteroid slots against the real contributor API."""
from contextlib import contextmanager
from pathlib import Path
import sys
import time
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]
from app.asteroids.api import router
from app.rubin.storage import read_json
from local_runner import asteroids as native
from local_runner.cloud import CloudError
from test_asteroid_autonomous import account, manager


class Cloud:
    """The website's device route: slot paths map to this device's contributor keys."""
    def __init__(self, m, owner, device):
        app = FastAPI(); app.include_router(router(m, lambda: None))
        self.client, self.owner, self.device = TestClient(app), owner, device
        self.user = {'id': owner}; self.connection = {'token': 'x'}
        self.calls = []

    def path(self, path):
        _, _, _, _, _, slot, *rest = path.split('/')
        return f'/asteroids/{self.owner}/auto/device-{self.device}-{slot}/' + '/'.join(rest)

    def request(self, method, path, *, json=None, timeout=None):
        self.calls.append(path.split('/', 6)[-1])
        response = self.client.request(method, self.path(path), json=json)
        if response.status_code >= 400: raise CloudError(response.json().get('detail', 'error'), response.status_code)
        return response.json()

    @contextmanager
    def stream(self, path, **_):
        self.calls.append(path.split('/', 6)[-1])
        response = self.client.get(self.path(path))
        if response.status_code >= 400: raise CloudError('unavailable', response.status_code)
        yield response


def until(predicate, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate(): return True
        time.sleep(.05)
    return False


@pytest.mark.skipif(sys.platform not in ('darwin', 'linux'), reason='Helper slots run on macOS and Linux')
def test_native_slot_downloads_runs_the_shared_pipeline_and_reports_the_field_outcome(tmp_path, monkeypatch):
    m = manager(tmp_path / 'server', monkeypatch); owner = account(m)
    cloud = Cloud(m, owner, uuid4())
    pool = native.AsteroidPool(cloud, tmp_path / 'helper')
    pool.configure(enabled=True, workers=1)
    try:
        # The fixture images are not FITS: the unchanged pixel pipeline rejects
        # them inside the child, and the helper reports a field outcome.
        assert until(lambda: pool.totals['failed'] >= 1), (pool.public_state(), cloud.calls)
    finally:
        pool.configure(enabled=False); pool.stop()
    assert any(c.endswith('/failure') for c in cloud.calls)
    assert pool.recent[0]['state'] == 'failed' and 'checksum' not in pool.recent[0]['reason'], pool.recent
    assert any(c.endswith('/files/0') for c in cloud.calls) and any(c.endswith('/sources/7') for c in cloud.calls)
    state = read_json(m.shared.root / 'registry.json')
    failed = [f for f in state['fields'].values() if f.get('field_failures')]
    assert failed, pool.recent
    assert failed[0]['field_failures'][0].startswith('device-') and not failed[0].get('lease')
    summary = m.autonomous.summary(owner)
    assert summary['totals']['failed'] >= 1 and summary['contributors'][0]['runtime'] == 'native'
    assert read_json(tmp_path / 'helper' / 'private' / 'asteroids.json') == {'enabled': False, 'workers': 1}
    assert not (tmp_path / 'helper' / 'work' / 'asteroids-auto' / 'slot-0').exists()


def test_corrupt_transfer_is_retried_rather_than_retiring_the_field(tmp_path, monkeypatch):
    m = manager(tmp_path / 'server', monkeypatch); owner = account(m)
    cloud = Cloud(m, owner, uuid4())
    original = cloud.stream

    @contextmanager
    def corrupted(path, **kwargs):
        with original(path, **kwargs) as response:
            class Body:
                def iter_bytes(self, size): yield b'x' + response.content[1:]
            yield Body()
    cloud.stream = corrupted
    pool = native.AsteroidPool(cloud, tmp_path / 'helper')
    pool.configure(enabled=True, workers=1)
    try:
        assert until(lambda: pool.totals['failed'] >= 1)
    finally:
        pool.configure(enabled=False); pool.stop()
    entry = next(f for f in read_json(m.shared.root / 'registry.json')['fields'].values() if f.get('attempts'))
    assert not entry.get('field_failures') and entry['retry_after'] < time.time() + 3700
    assert 'checksum' in pool.recent[0]['reason']


def test_outdated_helper_pauses_itself(tmp_path, monkeypatch):
    m = manager(tmp_path / 'server', monkeypatch); owner = account(m)
    cloud = Cloud(m, owner, uuid4())
    pool = native.AsteroidPool(cloud, tmp_path / 'helper')
    pool.science = {'pixels.py': '0' * 64}
    pool.configure(enabled=True, workers=1)
    try:
        assert until(lambda: not pool.enabled)
    finally:
        pool.stop()
    assert 'updated helper' in pool.error
    with pytest.raises(ValueError): pool.configure(enabled=True, workers=pool.max_workers + 1)
