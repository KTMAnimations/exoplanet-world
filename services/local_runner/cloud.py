from __future__ import annotations

import json
import os
import secrets
import time
from contextlib import contextmanager
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from threading import Lock
from uuid import uuid4

import httpx


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, value) -> None:
    import tempfile
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.write-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
        Path(name).replace(path)
    finally:
        Path(name).unlink(missing_ok=True)


class CloudError(ValueError):
    def __init__(self, message: str, status: int = 503):
        super().__init__(message)
        self.status = status


class _NoStoredCookies(DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False  # Device authorization stays explicit on every request.


class CloudConnection:
    def __init__(self, root: Path, server: str, port: int):
        self.root, self.server, self.port = root, server.rstrip("/"), port
        self.lock = Lock()
        self.path = root / "connection.json"
        self.connection = read_json(self.path, {})
        if self.connection.get("server") != self.server:
            self.connection = {"server": self.server}
        self.error = ""
        self._http_lock = Lock()
        self._http = None
        self._http_requests = 0
        self._closed = False

    @contextmanager
    def _client(self):
        with self._http_lock:
            if self._closed:
                raise CloudError("The local helper is shutting down. Local data is safe.")
            if self._http is None:
                # httpx.Client supports concurrent threads. Keep idle sockets
                # longer than the ten-second discovery heartbeat interval.
                self._http = httpx.Client(follow_redirects=False,
                    limits=httpx.Limits(max_connections=64, max_keepalive_connections=32, keepalive_expiry=30),
                    cookies=CookieJar(policy=_NoStoredCookies()))
            client = self._http
            self._http_requests += 1
        try:
            yield client
        finally:
            with self._http_lock:
                self._http_requests -= 1
                closing = self._http if self._closed and not self._http_requests else None
                if closing is not None:
                    self._http = None
            if closing is not None:
                closing.close()

    def close(self):
        """Stop new requests, letting active uploads retain their connection."""
        with self._http_lock:
            self._closed = True
            closing = self._http if not self._http_requests else None
            if closing is not None:
                self._http = None
        if closing is not None:
            closing.close()

    @property
    def user(self):
        return self.connection.get("user")

    def request(self, method: str, path: str, *, authenticated=True, **kwargs):
        headers = kwargs.pop("headers", {})
        if authenticated:
            token = self.connection.get("token")
            if not token:
                raise CloudError("Connect this computer to your account first.", 428)
            headers["Authorization"] = f"Bearer {token}"
        try:
            timeout = kwargs.pop("timeout", httpx.Timeout(150 if path.endswith("/results") else 20, connect=10))
            with self._client() as client:
                response = client.request(method, self.server + path, headers=headers, timeout=timeout, **kwargs)
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError
        except (httpx.HTTPError, ValueError):
            raise CloudError("The website cannot be reached. Local data is safe; synchronization will retry.") from None
        if response.status_code >= 400:
            if response.status_code == 401:
                self.connection["revoked"] = True
                write_json(self.path, self.connection)
            raise CloudError(str(payload.get("error", "Could not synchronize local results."))[:2000], response.status_code)
        return payload

    @contextmanager
    def stream(self, path: str, *, headers=None, params=None):
        """Stream an authenticated input without buffering it in the helper."""
        token = self.connection.get('token')
        if not token:
            raise CloudError('Connect this computer to your account first.', 428)
        try:
            with self._client() as client, client.stream('GET', self.server + path,
                    headers={**(headers or {}), 'Authorization': f'Bearer {token}'}, params=params,
                    timeout=httpx.Timeout(90, connect=10)) as response:
                if response.status_code >= 400:
                    raise CloudError('The assigned input is temporarily unavailable.', response.status_code)
                yield response
        except httpx.HTTPError:
            raise CloudError('The input transfer was interrupted; it will resume.') from None

    def begin_pairing(self):
        with self.lock:
            result = self.request("POST", "/api/local/pair", authenticated=False,
                                  json={"name": os.environ.get("EXOPLANET_WORLD_LOCAL_NAME", os.environ.get("EXORELAY_LOCAL_NAME")) or __import__("socket").gethostname()[:80], "port": self.port})
            self.connection = {"server": self.server, "token": result["token"], "id": result["id"],
                               "code": result["code"], "verificationUrl": self.server + result["verificationUrl"]}
            write_json(self.path, self.connection)
            self.error = ""
            return self.public_state()

    def check_pairing(self):
        if not self.connection.get("token") or self.connection.get("revoked"):
            return
        result = self.request("GET", "/api/local/pair")
        if result.get("connected"):
            self.connection["user"] = result["user"]
            self.connection.pop("code", None)
            self.connection.pop("verificationUrl", None)
            write_json(self.path, self.connection)

    def public_state(self):
        return {"server": self.server, "user": self.user, "code": self.connection.get("code"),
                "verificationUrl": self.connection.get("verificationUrl"), "revoked": bool(self.connection.get("revoked")),
                "error": self.error, "port": self.port}

    def private_access(self, method="GET", password=None):
        with self.lock:
            if not self.user:
                return {"signed_in": False, "unlocked": False}
            if method == "DELETE":
                self.connection.pop("private_access_token", None)
                write_json(self.path, self.connection)
                return {"signed_in": True, "unlocked": False}
            payload = self.request(method, "/api/local/access",
                headers={"x-private-workspace-token": self.connection.get("private_access_token", "")},
                **({"json": {"password": password}} if method == "POST" else {}))
            token = payload.pop("token", None)
            if token:
                self.connection["private_access_token"] = token
                write_json(self.path, self.connection)
            return payload

    def manifest(self, job_id):
        return read_json(self.root / "jobs" / f"{job_id}.json")

    def save(self, manifest):
        write_json(self.root / "jobs" / f"{manifest['job_id']}.json", manifest)

    def new_attempt(self, manifest):
        from app.local_results import worker_digest
        manifest.update(attempt=str(uuid4()), sequence=0, synced=False, sync_error="", retry_after=0, failures=0)
        manifest.setdefault("recovery_key", secrets.token_urlsafe(32))
        manifest["worker_sha256"] = worker_digest()
        self.save(manifest)

    def sync_once(self, store, *, force=False):
        from app.local_results import export_bundle
        with self.lock:
            try:
                self.check_pairing()
                if not self.user or self.connection.get("revoked"):
                    return
                for path in sorted((self.root / "jobs").glob("*.json")):
                    manifest = read_json(path)
                    if not manifest or manifest.get("user_id") != self.user["id"]:
                        continue
                    job_id = manifest["job_id"]
                    status = store.get(job_id)
                    if status is None:
                        continue
                    if status.state.value == "succeeded" and manifest.get("synced"):
                        continue
                    if not force and manifest.get("retry_after", 0) > time.time():
                        continue
                    try:
                        if (manifest.get("registered_attempt") != manifest["attempt"]
                                or manifest.get("registered_device") != self.connection.get("id")):
                            self.request("POST", "/api/local/jobs", json={"jobId": job_id, "attempt": manifest["attempt"],
                                "recoveryKey": manifest["recovery_key"],
                                "previousAttempt": manifest.get("registered_attempt"), "sourceName": manifest["source_name"],
                                "sourceSize": manifest["source_size"], "checksumSha256": manifest["checksum_sha256"]})
                            manifest["registered_attempt"] = manifest["attempt"]
                            manifest["registered_device"] = self.connection.get("id")
                            self.save(manifest)
                        manifest["sequence"] += 1
                        self.save(manifest)
                        self.request("POST", f"/api/local/jobs/{job_id}/status", json={"attempt": manifest["attempt"],
                            "sequence": manifest["sequence"], "state": status.state.value, "progress": status.progress,
                            "message": status.message, "target": status.target, "telescope": status.telescope,
                            "observedAt": status.observed_at, "frameCount": status.frame_count, "error": status.error})
                        if status.state.value == "succeeded" and not manifest.get("synced"):
                            root = store.path.parent / job_id
                            # Retain the original first-frame header used by the existing AAVSO setup service.
                            setup = read_json(root / "observing-setup.json", {})
                            if str(setup.get("telescope", "")).startswith("LCO"):
                                from app.observing_setup import refresh_lco_setup
                                refresh_lco_setup(root)
                            package = self.root / f"{job_id}.zip"
                            try:
                                digest = export_bundle(root, package, job_id=job_id, attempt=manifest["attempt"],
                                    source_sha256=manifest["checksum_sha256"], worker_sha256=manifest["worker_sha256"], metadata={"target": status.target,
                                    "telescope": status.telescope, "observed_at": status.observed_at,
                                    "frame_count": status.frame_count, "initialization_path": ""})
                                with package.open("rb") as content:
                                    self.request("POST", f"/api/local/jobs/{job_id}/results", content=content,
                                        headers={"Content-Type": "application/zip", "x-local-attempt": manifest["attempt"],
                                                 "x-content-sha256": digest})
                                manifest["synced"] = True
                            finally:
                                package.unlink(missing_ok=True)
                        manifest["sync_error"] = ""
                        manifest.update(failures=0, retry_after=0)
                    except (CloudError, OSError, ValueError) as error:
                        manifest["sync_error"] = str(error)[:2000]
                        manifest["failures"] = min(8, manifest.get("failures", 0) + 1)
                        manifest["retry_after"] = time.time() + min(300, 2 ** manifest["failures"] * 4)
                    self.save(manifest)
                self.error = ""
            except (CloudError, OSError, ValueError) as error:
                self.error = str(error)[:2000]
