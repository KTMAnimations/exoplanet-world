"""Internal API: the web service authenticates devices and account ownership."""
import asyncio
import tempfile
import zipfile
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import remote
from .archive import root
from .limits import JOB_BYTES, FREE_BYTES


class ComputerControl(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    enabled: bool


class Poll(BaseModel):
    model_config = ConfigDict(extra='forbid')
    protocol: dict
    name: str = Field(min_length=1, max_length=80)
    platform: str = Field(max_length=20)
    busy: bool = False
    slot: int = Field(default=0, ge=0, le=31, strict=True)
    slots: int = Field(default=1, ge=1, le=32, strict=True)
    job: str | None = Field(default=None, pattern=r'^[a-f0-9-]{36}$')
    attempt: str | None = Field(default=None, pattern=r'^[a-f0-9-]{36}$')
    progress: int = Field(default=0, ge=0, le=100)
    message: str = Field(default='', max_length=500)
    error: str = Field(default='', max_length=500)
    abandon: bool = False

    @model_validator(mode='after')
    def valid_slot(self):
        if self.slot >= self.slots:
            raise ValueError('The worker slot must be below this computer’s slot count.')
        return self


def router(manager):
    api = APIRouter()

    @api.get('/computers')
    def computers(owner: UUID):
        with manager.lock:
            return {'computers': remote.status(owner)}

    @api.post('/computers/{device}')
    def control(owner: UUID, device: UUID, body: ComputerControl):
        with manager.lock:
            return remote.control(owner, device, body.enabled)

    @api.post('/computers/{device}/poll')
    def poll(owner: UUID, device: UUID, body: Poll):
        from .remote_metadata import prepare_assignment
        with manager.lock:
            response = remote.poll(manager, owner, device, body)
        return prepare_assignment(manager, response, body)

    @api.post('/computers/{device}/results/{job}')
    async def results(owner: UUID, device: UUID, job: UUID, request: Request):
        import shutil
        import re
        from .remote_bundle import digest
        if request.headers.get('content-type') != 'application/zip':
            raise HTTPException(415, 'Send a discovery evidence ZIP.')
        try:
            attempt = UUID(request.headers.get('x-local-attempt', ''))
        except ValueError:
            raise HTTPException(422, 'Invalid search attempt.') from None
        checksum = request.headers.get('x-content-sha256', '')
        if not re.fullmatch('[a-f0-9]{64}', checksum):
            raise HTTPException(422, 'Missing evidence checksum.')
        def authorize():
            # The supervisor/publication lock can be held by another thread.
            # Waiting for it on the event loop stalls every upload and health
            # request, even though publication itself already runs in a thread.
            with manager.lock:
                try:
                    existing = manager.read(remote.ledger.SHARED_OWNER, job)
                except FileNotFoundError:
                    raise HTTPException(409, 'Search is no longer available.') from None
                identity = existing.get('remote_execution') or existing.get('remote_receipt', {})
                if (identity.get('owner') != str(owner) or identity.get('device') != str(device)
                        or identity.get('attempt') != str(attempt)):
                    raise HTTPException(409, 'This search assignment was superseded.')
        await asyncio.to_thread(authorize)
        # Upload outside the manager lock. Authenticate/fence again at publication.
        directory = root() / 'incoming'
        directory.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, suffix='.zip') as output:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > JOB_BYTES: raise HTTPException(413, 'Discovery package exceeds its size budget.')
                if shutil.disk_usage(directory).free < FREE_BYTES + len(chunk):
                    raise HTTPException(507, 'Discovery is waiting for disk space.')
                output.write(chunk)
            output.flush()
            if await asyncio.to_thread(digest, output.name) != checksum:
                raise HTTPException(422, 'Discovery package checksum mismatch.')
            def publish():
                with manager.lock:
                    try:
                        return remote.accept(manager, owner, device, job, attempt, output.name, checksum)
                    except FileNotFoundError:
                        raise HTTPException(409, 'Search is no longer available.') from None
                    except remote.remote_bundle.MissingCatalogs as exc:
                        raise HTTPException(424, str(exc)) from None
                    except remote.CapacityError as exc:
                        # Keep the assignment and its locally retained package;
                        # a capacity retry is not invalid scientific evidence.
                        raise HTTPException(507, str(exc)) from None
                    except (ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
                        raise HTTPException(422, str(exc)) from None
            return await asyncio.to_thread(publish)

    return api
