"""Isolated helper UI fixture with the real native Moons client and children."""
from contextlib import asynccontextmanager
import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'services'), str(ROOT / 'services/worker')]
spec = importlib.util.spec_from_file_location('native_fixture', ROOT / 'scripts/test-moons-native.py')
fixture = importlib.util.module_from_spec(spec); spec.loader.exec_module(fixture)
from local_runner import app as helper

location = Path(os.environ.get('MOONS_HELPER_ROOT', 'runtime/moons-helper-fixture')).resolve()
if 'moons' not in location.name or location == ROOT:
    raise RuntimeError('Use an explicitly owned Moons helper fixture directory.')
os.environ['EXOPLANET_WORLD_WORK_ROOT'] = str(location / 'work')
os.environ['EXOPLANET_WORLD_DATA_ROOT'] = str(location / 'data')
os.environ['EXOPLANET_WORLD_WORKER_TOKEN'] = 'moons-local-test'
os.environ['EXOPLANET_WORLD_LOCAL_DISCOVERY_WORKERS'] = '1'

class Cloud(fixture.FixtureCloud):
    def __init__(self, root, server, port):
        super().__init__(root, server)
        self.port = port
        self.connection['user']['observerCode'] = 'SYNTHETIC'
    def sync_once(self, *_args, **_kwargs): pass

helper.CloudConnection = Cloud

class Executions:
    jobs = {}
    busy = False
    def count(self): return int(self.busy)
    def cancel(self, _id): pass

@asynccontextmanager
async def lifespan(_app): yield

worker = SimpleNamespace(app=FastAPI(), lifespan=lifespan, executions=Executions(), store=SimpleNamespace())
app = helper.create_app(location, os.environ.get('MOONS_FIXTURE_URL', 'http://127.0.0.1:8811'),
    int(os.environ.get('MOONS_HELPER_PORT', '8872')), worker=worker,
    static=ROOT / '.local-build/exoplanet-world-local/local_runner/static')
# This fixture tests only Moons. Do not start another survey from a fake account.
app.state.discovery.start = lambda: None
app.state.discovery.stop = lambda: None

@app.post('/__test/foreground/{busy}')
def foreground(busy: bool):
    worker.executions.busy = busy
    return {'busy': busy}
