"""Loopback-only browser fixture with real archive science and isolated storage.

Run: EXOPLANET_ASTEROID_FIXTURE_ROOT=runtime/asteroids-browser python -m uvicorn
asteroids-api:app --app-dir scripts/fixtures --host 127.0.0.1 --port 8112
The browser driver replaces only the web account/session boundary. The worker
router, real archive adapter, matching, images, review persistence and export
run unchanged. Never mount this test app on a public listener.
"""
from contextlib import asynccontextmanager
import os
from pathlib import Path
import sys

from fastapi import FastAPI, Header, HTTPException

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"services/worker"))
from app.asteroids.api import router
from app.asteroids.manager import AsteroidManager

if os.environ.get('EXOPLANET_ASTEROID_FIXTURE_FORBID_SERVER_PIXELS') == '1':
    from app.asteroids import pixels
    def forbidden_server_analysis(*args, **kwargs):
        raise AssertionError('Device integration test attempted server pixel analysis')
    pixels.run = forbidden_server_analysis

manager=AsteroidManager(root=Path(os.environ["EXOPLANET_ASTEROID_FIXTURE_ROOT"]))

@asynccontextmanager
async def lifespan(app):
    manager.start()
    yield
    manager.stop()

def authorize(authorization:str|None=Header(default=None)):
    if authorization!='Bearer asteroid-fixture-only':raise HTTPException(401)

app=FastAPI(lifespan=lifespan)
app.include_router(router(manager,authorize))
