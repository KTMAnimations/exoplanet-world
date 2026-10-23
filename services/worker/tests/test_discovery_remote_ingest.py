"""Concurrent evidence uploads must not block the worker's ASGI event loop."""
import asyncio
import hashlib
import os
from pathlib import Path
import tempfile
from threading import Event, RLock, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI
import httpx

from app.discovery import remote
from app.discovery.remote_api import router


class RemoteIngestTests(unittest.IsolatedAsyncioTestCase):
    async def test_waiting_for_publication_lock_keeps_health_requests_responsive(self):
        owner, device, job, attempt = (uuid4() for _ in range(4))
        manager = SimpleNamespace(lock=RLock(), read=Mock(return_value={
            'remote_execution': {'owner': str(owner), 'device': str(device), 'attempt': str(attempt)}}))
        app = FastAPI()
        app.include_router(router(manager))

        @app.get('/health')
        async def health():
            return {'ok': True}

        locked, release = Event(), Event()
        def hold_publication_lock():
            with manager.lock:
                locked.set()
                release.wait(1)
        holder = Thread(target=hold_publication_lock)
        holder.start()
        self.assertTrue(locked.wait(1))
        body = b'fixture evidence'
        headers = {'content-type': 'application/zip', 'x-local-attempt': str(attempt),
                   'x-content-sha256': hashlib.sha256(body).hexdigest()}
        try:
            with tempfile.TemporaryDirectory() as folder, \
                    patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': folder}), \
                    patch.object(remote, 'accept_parallel', return_value={'accepted': True}) as accept:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                    started = time.monotonic()
                    upload = asyncio.create_task(client.post(
                        f'/computers/{device}/results/{job}', params={'owner': str(owner)}, content=body, headers=headers))
                    await asyncio.sleep(.02)
                    response = await client.get('/health')
                    elapsed = time.monotonic() - started
                    release.set()
                    accepted = await upload
                    self.assertEqual(response.status_code, 200)
                    self.assertLess(elapsed, .5, 'An upload waiting for the supervisor lock blocked unrelated requests')
                    self.assertEqual(accepted.status_code, 200)
                    accept.assert_called_once()
                    self.assertEqual(list((Path(folder) / 'discovery/incoming').iterdir()), [])
        finally:
            release.set()
            holder.join(2)


if __name__ == '__main__':
    unittest.main()
