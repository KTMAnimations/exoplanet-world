from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
from urllib.parse import unquote, urlencode
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from .cloud import CloudConnection, CloudError, read_json, write_json


async def json_body(request: Request, limit=160_000):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise HTTPException(413, "Request is too large.")
    try:
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Invalid JSON request.") from None



def archive_flag_key(run):
    fields = [run[field] for field in ("night", "target", "telescope", "site", "camera", "exposure", "filter")]
    if run.get("provider") == "lco":
        fields += ["lco", str(run.get("dataset_scope", ""))]
    values = [value.strip().lower() if isinstance(value, str) else int(value) if isinstance(value, float) and value.is_integer() else value for value in fields]
    return hashlib.sha256(json.dumps(values, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def archive_is_bad(flags, user_id, run):
    personal = flags.get(user_id, {})
    keys = [archive_flag_key(run)]
    if run.get("provider") == "lco" and run.get("dataset_scope") == "night":
        keys += [archive_flag_key({**run, "dataset_scope": request}) for request in run.get("request_ids", [])]
    return bool(personal.get(run["id"])) or any(personal.get(key) for key in keys)


def create_app(root: Path, server: str, port: int, *, worker=None, static: Path | None = None):
    from .discovery_resources import resources, evidence_budget
    discovery_plan = resources()
    # Configure the helper's retained-evidence budget before worker imports read it.
    if not any(key in os.environ for key in ('EXOPLANET_WORLD_DISCOVERY_EVIDENCE_BYTES', 'EXORELAY_DISCOVERY_EVIDENCE_BYTES')):
        os.environ['EXOPLANET_WORLD_DISCOVERY_EVIDENCE_BYTES'] = str(evidence_budget(discovery_plan['workers']))
    if worker is None:
        from app import main as worker
    from app.storage import require_space
    from app.runner import _safe_child
    cloud = CloudConnection(root / "private", server, port)
    from .discovery import DiscoveryPool
    discovery_client = DiscoveryPool(cloud, root, lambda: bool(worker.executions.count()), workers=discovery_plan['workers'])
    from .moons import MoonsPool
    from .asteroids import AsteroidPool
    reserved = {'moons': 0, 'asteroids': 0}

    def reserve(kind, count):
        reserved[kind] = count
        for client in discovery_client.clients[:sum(reserved.values())]:
            # Stop the numerical process before admitting Moons or asteroid
            # workers; the discovery heartbeat retains its resumable assignment.
            client.suspend(True)
            if not client.saved:
                client.terminate()

    moons_client = MoonsPool(cloud, root, lambda: bool(worker.executions.count()), lambda count: reserve('moons', count))
    asteroid_client = AsteroidPool(cloud, root, lambda: bool(worker.executions.count()), lambda count: reserve('asteroids', count))
    for client in discovery_client.clients:
        client.busy = lambda slot=client.slot: bool(worker.executions.count()) or slot < sum(reserved.values())
    session = secrets.token_urlsafe(32)
    static = static or Path(__file__).with_name("static")
    origin = f"http://127.0.0.1:{port}"
    internal_headers = {"Authorization": f"Bearer {os.environ['EXOPLANET_WORLD_WORKER_TOKEN' if 'EXOPLANET_WORLD_WORKER_TOKEN' in os.environ else 'EXORELAY_WORKER_TOKEN']}"}

    async def native(method, path, *, body=None, params=None):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=worker.app), base_url="http://worker") as client:
            response = await client.request(method, path, json=body, params=params, headers=internal_headers, timeout=120)
        return JSONResponse(response.json(), status_code=response.status_code)

    def owned(job_id):
        try:
            if str(UUID(job_id)) != job_id:
                raise ValueError
        except ValueError:
            raise HTTPException(404, "Observation not found.") from None
        manifest = cloud.manifest(job_id)
        if not cloud.user or not manifest or manifest["user_id"] != cloud.user["id"]:
            raise HTTPException(404, "Observation not found for this account.")
        return manifest

    def job_record(job_id):
        manifest = owned(job_id)
        status = worker.store.get(job_id)
        if status is None:
            raise HTTPException(404, "Observation not found.")
        quality = status.quality.model_dump() if status.quality else None
        keys = {"residual_scatter_percent": "residualScatterPercent", "comparison_star": "comparisonStar",
                "transit_depth_percent": "transitDepthPercent", "transit_depth_uncertainty_percent": "transitDepthUncertaintyPercent",
                "radius_ratio": "radiusRatio", "radius_ratio_uncertainty": "radiusRatioUncertainty",
                "transit_outside_frames": "transitOutsideFrames"}
        return {"id": job_id, "sourceName": manifest["source_name"], "sourceSize": manifest["source_size"],
                "checksumSha256": manifest["checksum_sha256"], "state": status.state.value, "progress": status.progress,
                "message": status.message, "target": status.target, "telescope": status.telescope,
                "observedAt": status.observed_at, "frameCount": status.frame_count,
                "artifacts": [a.model_dump() for a in status.artifacts], "quality": {keys[k]: v for k, v in quality.items()} if quality else None,
                "submission": None, "error": status.error, "logTail": status.log_tail,
                "createdAt": manifest["created_at"], "updatedAt": datetime.now(timezone.utc).isoformat(),
                "synced": manifest.get("synced", False), "syncError": manifest.get("sync_error", ""),
                "websiteUrl": f"{cloud.server}/observations/{job_id}"}

    def save_source(job_id, name, size, checksum, **extra):
        manifest = {"job_id": job_id, "user_id": cloud.user["id"], "source_name": name, "source_size": size,
                    "checksum_sha256": checksum, "created_at": datetime.now(timezone.utc).isoformat(), **extra}
        cloud.new_attempt(manifest)
        return manifest

    @asynccontextmanager
    async def lifespan(_app):
        async def synchronize():
            while True:
                await asyncio.to_thread(cloud.sync_once, worker.store)
                await asyncio.sleep(4)
        async with worker.lifespan(worker.app):
            task = asyncio.create_task(synchronize())
            try:
                discovery_client.start()
                moons_client.start()
                asteroid_client.start()
                yield
            finally:
                try:
                    await asyncio.to_thread(asteroid_client.stop)
                    await asyncio.to_thread(moons_client.stop)
                    await asyncio.to_thread(discovery_client.stop)
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                    for job_id in list(worker.executions.jobs):
                        await asyncio.to_thread(worker.executions.cancel, job_id)
                finally:
                    cloud.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cloud, app.state.worker = cloud, worker
    app.state.discovery = discovery_client
    app.state.moons = moons_client
    app.state.asteroids = asteroid_client

    @app.get('/api/local/asteroids')
    async def asteroids_status():
        return asteroid_client.public_state()

    @app.post('/api/local/asteroids')
    async def asteroids_control(request: Request):
        if not cloud.user or cloud.connection.get('revoked'):
            raise HTTPException(428, 'Connect this computer first.')
        body = await json_body(request, 4096)
        if set(body) - {'enabled', 'workers'} or 'enabled' not in body:
            raise HTTPException(422, 'Choose whether to start or pause asteroid search.')
        try:
            await asyncio.to_thread(asteroid_client.configure, **body)
        except (ValueError, TypeError) as error:
            raise HTTPException(422, str(error)) from None
        return asteroid_client.public_state()

    @app.get('/api/local/discovery')
    async def discovery_status():
        return discovery_client.public_state()

    @app.get('/api/local/moons')
    async def moons_status():
        return moons_client.public_state()

    @app.post('/api/local/moons')
    async def moons_control(request: Request):
        if not cloud.user or cloud.connection.get('revoked'):
            raise HTTPException(428, 'Connect this computer first.')
        body = await json_body(request, 4096)
        if set(body) - {'enabled', 'workers', 'memory_mib', 'automatic'} or 'enabled' not in body:
            raise HTTPException(422, 'Choose whether to start or pause Moons.')
        try:
            moons_client.configure(**body)
        except (ValueError, TypeError) as error:
            raise HTTPException(422, str(error)) from None
        return moons_client.public_state()

    @app.exception_handler(HTTPException)
    async def failure(_request, error):
        return JSONResponse({"error": error.detail}, status_code=error.status_code)

    @app.exception_handler(CloudError)
    async def cloud_failure(_request, error):
        return JSONResponse({"error": str(error)}, status_code=error.status)

    @app.middleware("http")
    async def local_security(request: Request, call_next):
        # Loopback binding alone does not stop DNS rebinding or cross-site requests.
        if request.headers.get("host") != f"127.0.0.1:{port}":
            return JSONResponse({"error": "Invalid local host."}, status_code=403)
        if request.url.path.startswith("/api/"):
            if not secrets.compare_digest(request.cookies.get("exo_local_session", ""), session):
                return JSONResponse({"error": "Open the local workspace first."}, status_code=401)
            if request.method not in {"GET", "HEAD"} and request.headers.get("origin") != origin:
                return JSONResponse({"error": "Cross-origin local request rejected."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; connect-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'; base-uri 'self'; object-src 'none'"
        return response

    @app.get("/api/local/account")
    async def account():
        return {**cloud.public_state(), 'discovery': discovery_client.public_state(), 'moons': moons_client.public_state(),
                'asteroids': asteroid_client.public_state()}

    @app.post("/api/local/connect")
    async def connect():
        return await asyncio.to_thread(cloud.begin_pairing)

    @app.post("/api/local/sync")
    async def synchronize_now():
        await asyncio.to_thread(cloud.sync_once, worker.store, force=True)
        return cloud.public_state()

    @app.api_route("/api/discovery/access", methods=["GET", "POST", "DELETE"])
    async def private_access(request: Request):
        password = None
        if request.method == "POST":
            body = await json_body(request, 4096)
            password = body.get("password")
            if not isinstance(password, str) or len(password) > 256:
                raise HTTPException(400, "Enter the password.")
        return await asyncio.to_thread(cloud.private_access, request.method, password)

    @app.get("/api/jobs")
    async def jobs():
        if not cloud.user:
            return {"jobs": []}
        records = []
        for path in (cloud.root / "jobs").glob("*.json"):
            try:
                records.append(job_record(path.stem))
            except HTTPException:
                pass
        return {"jobs": sorted(records, key=lambda job: job["createdAt"], reverse=True)}

    @app.post("/api/jobs")
    async def upload(request: Request):
        if not cloud.user:
            raise HTTPException(428, "Connect your account before choosing an observation.")
        name = Path(unquote(request.headers.get("x-file-name", "observation.zip")).replace("\\", "/")).name
        name = re.sub(r"[^a-zA-Z0-9._ -]", "_", name)[:180]
        report = name.lower().endswith(".txt")
        if not report and not name.lower().endswith(".zip"):
            raise HTTPException(422, "Choose a ZIP or an EXOTIC report (.txt).")
        job_id = str(uuid4())
        directory = Path(os.environ["EXOPLANET_WORLD_DATA_ROOT" if "EXOPLANET_WORLD_DATA_ROOT" in os.environ else "EXORELAY_DATA_ROOT"]) / job_id
        directory.mkdir(parents=True)
        archive = directory / ("input.txt" if report else "input.zip")
        limit = 5_000_000 if report else int(os.environ.get("EXOPLANET_WORLD_MAX_UPLOAD_BYTES", os.environ.get("EXORELAY_MAX_UPLOAD_BYTES", 1024**3)))
        size, checked = 0, 0
        digest = hashlib.sha256()
        try:
            with archive.open("xb") as output:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(413, "Observation exceeds the local upload limit.")
                    if size - checked >= 16 * 1024**2 or checked == 0:
                        require_space(directory, len(chunk))
                        checked = size
                    digest.update(chunk)
                    await asyncio.to_thread(output.write, chunk)
            if not size:
                raise HTTPException(422, "The observation is empty.")
            save_source(job_id, name, size, digest.hexdigest())
            response = await native("POST", "/jobs", body={"job_id": job_id, "archive_path": f"{job_id}/{archive.name}",
                "observer_code": cloud.user["observerCode"], "inspect_only": True})
            if response.status_code >= 400:
                return response
            return JSONResponse({"job": job_record(job_id)}, status_code=202)
        except BaseException:
            if not worker.store.get(job_id):
                import shutil
                shutil.rmtree(directory)
                (cloud.root / "jobs" / f"{job_id}.json").unlink(missing_ok=True)
            raise

    @app.get("/api/lco/recent")
    async def recent_lco(refresh: bool = False):
        if not cloud.user:
            raise HTTPException(428, "Connect your account first.")
        response = await native("GET", "/lco/recent?refresh=true" if refresh else "/lco/recent")
        if response.status_code == 200:
            listing = json.loads(response.body)
            flags = read_json(cloud.root / "archive-flags.json", {})
            for run in listing.get("runs", []):
                run["badData"] = archive_is_bad(flags, cloud.user["id"], run)
            return JSONResponse(listing)
        return response

    @app.api_route("/api/microobservatory", methods=["GET", "POST"])
    @app.api_route("/api/lco", methods=["GET", "POST"])
    async def archive(request: Request):
        provider = request.url.path.rsplit("/", 1)[-1]
        if not cloud.user:
            raise HTTPException(428, "Connect your account first.")
        if request.method == "GET":
            response = await native("GET", f"/{provider}", params=request.query_params)
            if response.status_code == 200:
                listing = json.loads(response.body)
                flags = read_json(cloud.root / "archive-flags.json", {})
                for run in listing["runs"]:
                    run["badData"] = archive_is_bad(flags, cloud.user["id"], run)
                listing["submissionCheckError"] = "Review existing AAVSO observations before importing. Website submission checks still apply."
                return JSONResponse(listing)
            return response
        body = await json_body(request, 4096)
        if not re.fullmatch(r"[a-f0-9]{64}", str(body.get("runId", ""))):
            raise HTTPException(422, "Choose an observation from the archive.")
        if body.get("confirmImport") is not True:
            return JSONResponse({"confirmationRequired": True, "matches": [], "history": [],
                "submissionCheckError": "Check your AAVSO observations before importing this public dataset."}, status_code=409)
        job_id = str(uuid4())
        if provider == "lco":
            selected = await asyncio.to_thread(worker.lco.select, body["runId"], body.get("query"))
        else:
            selected = await asyncio.to_thread(worker.microobservatory.select, body["runId"])
        if archive_is_bad(read_json(cloud.root / "archive-flags.json", {}), cloud.user["id"], selected):
            return JSONResponse({"badData": True, "error": "Undo your bad-data flag before importing this dataset."}, status_code=409)
        fingerprint = hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()
        save_source(job_id, f"{'LCO' if provider == 'lco' else 'MicroObservatory'}-{selected['target']}-{selected['night']}.zip",
                    1, fingerprint, provider=provider, run_id=body["runId"], query=body.get("query"))
        response = await native("POST", "/jobs", body={"job_id": job_id, "archive_path": f"{job_id}/input.zip",
            "observer_code": cloud.user["observerCode"], "inspect_only": True,
            **({"lco_run": body["runId"], "lco_query": body.get("query")} if provider == "lco" else {"microobservatory_run": body["runId"]})})
        if response.status_code >= 400:
            return response
        return JSONResponse({"job": job_record(job_id)}, status_code=202)

    @app.api_route("/api/{provider}/flags", methods=["POST", "PUT"])
    async def flag(request: Request, provider: str):
        if provider not in {"microobservatory", "lco"} or not cloud.user:
            raise HTTPException(404, "Archive not found.")
        body = await json_body(request, 4096)
        run = body.get("runId")
        if not isinstance(run, str) or not re.fullmatch(r"[a-f0-9]{64}", run) or not isinstance(body.get("bad"), bool):
            raise HTTPException(422, "Invalid archive flag.")
        if provider == "lco":
            listing = await native("GET", "/lco", params=body.get("query", {}))
        else:
            listing = await native("GET", "/microobservatory")
        if listing.status_code >= 400:
            return listing
        selected = next((item for item in json.loads(listing.body)["runs"] if item["id"] == run), None)
        if selected is None:
            raise HTTPException(409, "This dataset changed. Reload the archive before flagging it.")
        flags = read_json(cloud.root / "archive-flags.json", {})
        personal = flags.setdefault(cloud.user["id"], {})
        personal[archive_flag_key(selected)] = body["bad"]
        personal[run] = body["bad"]
        if selected.get("provider") == "lco" and selected.get("dataset_scope") == "night" and not body["bad"]:
            for request_id in selected.get("request_ids", []):
                personal[archive_flag_key({**selected, "dataset_scope": request_id})] = False
        write_json(cloud.root / "archive-flags.json", flags)
        return {"bad": body["bad"], "badData": body["bad"]}

    @app.get("/api/candidate-parameters")
    async def candidate_parameters(request: Request):
        from app.planet_parameters import is_candidate
        name = request.query_params.get("name", "").strip()
        if len(name) > 80 or not is_candidate(name):
            raise HTTPException(422, "Enter a complete TOI, KOI or EPIC candidate designation.")
        # All compute locations use one catalog mapping; only public metadata
        # goes through the website, never local images or observation settings.
        return await asyncio.to_thread(cloud.request, "GET", "/api/candidate-parameters?" + urlencode({"name": name}), authenticated=False, timeout=25)

    @app.get("/api/planet-identity")
    async def planet(request: Request):
        # Public catalog metadata only; image data never passes through the website.
        name = request.query_params.get("name", "")
        if not 1 <= len(name) <= 80 or re.search(r"[\x00-\x1f/\\]", name):
            raise HTTPException(422, "Enter a planet or host name.")
        try:
            return await asyncio.to_thread(cloud.request, "GET", "/api/planet-identity?" + urlencode({"name": name}), authenticated=False)
        except CloudError:
            from app.catalog_targets import resolve_planet_coordinates, planet_host
            identity = await asyncio.to_thread(resolve_planet_coordinates, name)
            return {"planets": [{"name": identity["planet_name"], "aliases": [name, identity["planet_name"]],
                                "hosts": [planet_host(identity["planet_name"])]}] if identity else []}

    @app.post("/api/planet-transit-window")
    async def planet_transit_window(request: Request):
        body = await json_body(request, 512_000)
        return await asyncio.to_thread(cloud.request, "POST", "/api/planet-transit-window", json=body, timeout=35)

    @app.api_route("/api/account/astrometry", methods=["GET", "PUT", "DELETE"])
    async def astrometry(request: Request):
        if not cloud.user:
            raise HTTPException(428, "Connect your account first.")
        path = cloud.root / f"astrometry-{cloud.user['id']}.json"
        if request.method == "PUT":
            body = await json_body(request, 512)
            key = body.get("api_key", "")
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", key.strip()):
                raise HTTPException(422, "Enter a valid Astrometry.net API key.")
            write_json(path, {"key": key.strip()})
        elif request.method == "DELETE":
            path.unlink(missing_ok=True)
        return {"configured": bool(read_json(path, {}).get("key"))}

    @app.get("/api/jobs/{job_id}/chart")
    async def chart(request: Request, job_id: str):
        owned(job_id)
        from .finder_chart import finder_chart
        return await asyncio.to_thread(finder_chart, request.query_params.get("planet_name", ""), request.query_params.get("source"))

    @app.get("/api/finder-chart")
    async def finder_chart_image(request: Request):
        from .finder_chart import finder_chart_image
        return await asyncio.to_thread(finder_chart_image, request.query_params.get("planet_name", ""),
                                       worker.store.path.parent / "finder-charts", request.query_params.get("orientation"))

    @app.get("/api/jobs/{job_id}/quick-look")
    async def quick_look(job_id: str):
        owned(job_id)
        path = worker.store.path.parent / job_id / "quick-look.json"
        return {"preview": read_json(path) if path.is_file() and path.stat().st_size < 2 * 1024**2 else None}

    @app.get("/api/jobs/{job_id}/artifacts/{artifact:path}")
    async def artifact(job_id: str, artifact: str):
        record = job_record(job_id)
        if not any(item["path"] == artifact for item in record["artifacts"]):
            raise HTTPException(404, "Artifact not found.")
        path = _safe_child(worker.store.path.parent / job_id, artifact)
        if artifact == "submission.zip" and record["state"] == "succeeded":
            from app.runner import _create_submission_package, _validate_exotic_output
            _validate_exotic_output(path.parent / "output")
            _create_submission_package(path.parent / "output")
        return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")

    @app.get("/api/jobs/{job_id}")
    async def job(job_id: str):
        return {"job": job_record(job_id)}

    @app.delete("/api/jobs/{job_id}")
    async def remove_local(job_id: str):
        owned(job_id)
        await asyncio.to_thread(cloud.lock.acquire)
        try:
            response = await native("DELETE", f"/jobs/{job_id}")
            if response.status_code >= 400:
                return response
            import shutil
            data = _safe_child(Path(os.environ["EXOPLANET_WORLD_DATA_ROOT" if "EXOPLANET_WORLD_DATA_ROOT" in os.environ else "EXORELAY_DATA_ROOT"]), job_id)
            await asyncio.to_thread(shutil.rmtree, data, True)
            (cloud.root / "jobs" / f"{job_id}.json").unlink(missing_ok=True)
            return {"removed": True}
        finally:
            cloud.lock.release()

    @app.api_route("/api/jobs/{job_id}/{action:path}", methods=["GET", "POST", "PATCH", "DELETE"])
    async def action(request: Request, job_id: str, action: str):
        manifest = owned(job_id)
        if not re.fullmatch(r"[a-z0-9/-]+", action) or ".." in action:
            raise HTTPException(404, "Action not found.")
        body = await json_body(request) if request.method in {"POST", "PATCH"} and request.headers.get("content-type", "").startswith("application/json") else None
        params = dict(request.query_params)
        if action in {"run", "refit"}:
            body = {**(body or {}), "observer_code": cloud.user["observerCode"]}
        if action == "refit-filter":
            if request.method == "POST":
                body = {**(body or {}), "observer_code": cloud.user["observerCode"]}
            else:
                params["observer_code"] = cloud.user["observerCode"]
        if action == "selection/solve" and request.method == "POST":
            key = read_json(cloud.root / f"astrometry-{cloud.user['id']}.json", {}).get("key")
            body = {**(body or {}), **({"api_key": key} if key else {})}
        if action == "diagnostics" and request.method == "POST":
            if params.pop("stop", None) == "true":
                action += "/stop"
            elif params.pop("status", None) == "true":
                action += "/status"
        if action == "review/preparation" and request.method == "POST" and params.get("retry"):
            params.pop("retry")
        if action == "retry":
            if worker.store.get(job_id).state.value != "failed":
                raise HTTPException(409, "Only a failed observation can be retried.")
            body = {"job_id": job_id, "archive_path": f"{job_id}/{'input.txt' if manifest['source_name'].lower().endswith('.txt') else 'input.zip'}",
                    "observer_code": cloud.user["observerCode"], "inspect_only": True}
            action_path = "/jobs"
        else:
            action_path = f"/jobs/{job_id}/{action}"
        # Serialize attempt changes with the outbound result packager.
        starting = action in {"run", "refit", "refit-filter", "retry"} and request.method == "POST"
        if starting:
            await asyncio.to_thread(cloud.lock.acquire)
        try:
            response = await native(request.method, action_path, body=body, params=params)
            if starting and response.status_code < 400:
                cloud.new_attempt(manifest)
        finally:
            if starting:
                cloud.lock.release()
        if response.status_code >= 400:
            payload = json.loads(response.body)
            return JSONResponse({"error": payload.get("detail", "Could not process this observation.")}, status_code=response.status_code)
        if action in {"run", "refit", "refit-filter", "retry", "cancel", "stop-and-edit"} and request.method == "POST":
            return {"job": job_record(job_id)}
        return response

    @app.get("/{path:path}")
    async def page(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "Endpoint not found.")
        if path in {"workspace.js", "workspace.css", "icon.svg"}:
            return FileResponse(static / path)
        response = FileResponse(static / "index.html")
        response.set_cookie("exo_local_session", session, httponly=True, samesite="strict", path="/")
        return response

    return app
