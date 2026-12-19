#!/usr/bin/env python3
"""Root-owned restricted SSH receiver: CI-built frontend + native systemd services."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

APP = Path('/opt/exoplanet-world')
RELEASES = Path('/opt/exoplanet-world-releases')
NATIVE = Path('/opt/exoplanet-world-native')
SYSTEMD = Path('/etc/systemd/system')
SERVICES = ('worker', 'submission', 'web')
MAX_ARCHIVE = 100 * 1024**2
MAX_EXTRACTED = 250 * 1024**2
KEEP_RELEASES = 3
# While this file names a time still ahead, the worker and the site take no new imports, uploads or runs.
DRAIN = APP / 'runtime/work/.draining'


def parse_command(command: str) -> tuple[str, str, str]:
    parts = shlex.split(command)
    if parts == ['probe']:
        return 'probe', '', ''
    if len(parts) != 3 or parts[0] not in {'deploy', 'verify'}:
        raise ValueError('Only deploy/verify <commit SHA> <archive SHA256>, or probe, is allowed.')
    if not re.fullmatch('[a-f0-9]{40}', parts[1]) or not re.fullmatch('[a-f0-9]{64}', parts[2]):
        raise ValueError('Invalid release identifiers.')
    return tuple(parts)


def validate_archive(archive: Path) -> None:
    with tarfile.open(archive, 'r:gz') as bundle:
        members = bundle.getmembers()
        if not members or len(members) > 30_000 or sum(item.size for item in members) > MAX_EXTRACTED:
            raise ValueError('Release exceeds archive limits.')
        names = set()
        for item in members:
            path = PurePosixPath(item.name)
            if path.is_absolute() or '..' in path.parts or not (item.isfile() or item.isdir()):
                raise ValueError('Release contains an unsafe path or link.')
            if not path.parts:  # tar's root directory entry
                continue
            if path.parts[0] in {'runtime', 'data', 'work', '.git', 'node_modules', '.next'}:
                raise ValueError('Private data or build output must not be included in a release.')
            if any(part.startswith('.env') and part != '.env.example' for part in path.parts):
                raise ValueError('Private environment files must not be included in a release.')
            names.add(path.as_posix())
        required = {'package.json', 'package-lock.json', 'services/worker/requirements.txt',
                    'services/submission/requirements.txt', '.native/web/server.js', '.native/web/release.json'}
        if not required.issubset(names):
            raise ValueError('Release is missing source or the CI-built frontend.')


def run(*args: str, capture: bool = False, timeout: int = 2400, env: dict | None = None) -> str:
    result = subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE if capture else None,
                            timeout=timeout, env=env)
    return result.stdout.strip() if capture else ''


def active_plate_solves(root: Path) -> int:
    count = 0
    for file in root.glob('*/plate-solve*.json'):
        payload = json.loads(file.read_text())
        if file.name == 'plate-solve.json':
            identity = json.dumps([payload.get('reference_file'), payload.get('frame_review_revision')]).encode()
            replacement = file.parent / f'plate-solve-{hashlib.sha256(identity).hexdigest()}.json'
            if replacement.exists():
                continue  # per-frame record supersedes the legacy single-frame snapshot
        count += payload.get('state') in {'queued', 'uploading', 'solving'}
    return count


# A reduction running in someone's browser needs nothing from the server while EXOTIC computes, and it reports its
# progress again after a restart, so it is not waited for. One that has not checked in for two minutes has no
# browser running it. A browser run that is saving its results is still waited for.
BROWSER_RUN_UNAFFECTED = ("COALESCE(execution->>'kind' = 'local' AND (execution->>'phase' = 'computing' OR CASE "
    "WHEN execution->>'lastSeenAt' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z$' "
    "THEN (execution->>'lastSeenAt')::timestamptz < now() - interval '2 minutes' ELSE false END), false)")


def active_jobs(services=SERVICES) -> int:
    services = set(services)
    if not services.issubset(SERVICES):
        raise ValueError('Unknown service in deployment wait')
    clauses = []
    if 'worker' in services:
        clauses.append("state = 'uploading'")
        clauses.append("(state IN ('queued','running') AND NOT " + BROWSER_RUN_UNAFFECTED + ")")
    elif 'web' in services:
        clauses.append("state = 'uploading'")
    if services & {'web', 'submission'}:
        # Web requests await the submitter and finalize the database receipt.
        clauses.append("submission->>'state' = 'submitting'")
    if not clauses:
        return 0
    query = 'SELECT count(*) FROM jobs WHERE ' + ' OR '.join(clauses)
    count = int(run('runuser', '-u', 'postgres', '--', '/usr/bin/psql', '-d', 'exorelay', '-Atc', query,
                    capture=True, timeout=15))
    database = APP / 'runtime/work/jobs.sqlite3'
    if 'worker' in services and database.exists():
        try:
            with sqlite3.connect(f'file:{database}?mode=ro', uri=True, timeout=30) as connection:
                count += connection.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]
        except sqlite3.OperationalError:
            count += 1  # The worker holds its job database: it is busy.
    # Solves live in the worker; a frontend restart only reconnects their polling.
    if 'worker' in services:
        count += active_plate_solves(APP / 'runtime/work')
    return count


def hold_new_work(services, seconds: int) -> None:
    """Ask the worker and the site to finish what they have and take nothing new for `seconds`.

    The time is renewed while the deployment waits, so a receiver that stops also stops asking."""
    if not set(services) & {'worker', 'web'}:
        return
    try:
        pending = DRAIN.with_name(DRAIN.name + '.next')
        pending.write_text(str(int(time.time()) + seconds))
        pending.chmod(0o644)
        pending.replace(DRAIN)
    except OSError:
        pass  # Without the request the deployment still waits for an idle moment.


def accept_new_work() -> None:
    try:
        DRAIN.unlink(missing_ok=True)
    except OSError:
        pass


def wait_until_idle(services=SERVICES) -> None:
    deadline = time.monotonic() + 30 * 60
    while True:
        hold_new_work(services, 120)
        if not active_jobs(services):
            return
        if time.monotonic() >= deadline:
            raise RuntimeError('Users are still processing data. Deployment deferred; rerun after their jobs finish.')
        work = []
        if set(services) & {'web', 'worker'}: work.append('uploads')
        if 'worker' in services: work.extend(['reductions', 'plate solves'])
        if set(services) & {'web', 'submission'}: work.append('AAVSO submissions')
        print(f'Waiting for active {", ".join(work)} before restarting {", ".join(services)}.', flush=True)
        time.sleep(20)


def healthy() -> bool:
    try:
        with urllib.request.urlopen('http://127.0.0.1:3000/api/health', timeout=15) as response:
            return response.status == 200 and json.load(response).get('status') == 'ok'
    except (OSError, ValueError):
        return False


def wait_healthy() -> None:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if healthy():
            return
        time.sleep(2)
    raise RuntimeError('Application health check failed.')


def dependency_key(directory: Path, service: str) -> str:
    source = directory / 'services' / service
    lock = source / 'requirements-production.txt'
    payload = (source / 'requirements.txt').read_bytes() + (lock.read_bytes() if lock.exists() else b'')
    return hashlib.sha256(b'python3.11\0' + payload).hexdigest()[:20]


def prepare_release(directory: Path, sha: str) -> dict:
    manifest = json.loads((directory / '.native/web/release.json').read_text())
    architecture = {'aarch64': 'arm64', 'x86_64': 'x64'}.get(platform.machine())
    if manifest != {'sha': sha, 'platform': 'linux', 'arch': architecture}:
        raise ValueError('Frontend artifact does not match the tested commit or host architecture.')
    uv = str(NATIVE / 'tools/bin/uv')
    environment = {**os.environ, 'UV_NO_CACHE': '1', 'UV_PYTHON_INSTALL_DIR': str(NATIVE / 'python')}
    runtime = {'sha': sha, 'dependencies': {}}
    for service in ('worker', 'submission'):
        key = dependency_key(directory, service)
        runtime['dependencies'][service] = key
        venv = NATIVE / 'envs' / f'{service}-{key}'
        if not (venv / '.ready').exists():
            venv.parent.mkdir(parents=True, exist_ok=True)
            run(uv, 'venv', '--python', '3.11', str(venv), env=environment)
            lock = directory / 'services' / service / 'requirements-production.txt'
            requirements = lock if lock.exists() else directory / 'services' / service / 'requirements.txt'
            run(uv, 'pip', 'install', '--python', str(venv / 'bin/python'), '-r', str(requirements), env=environment)
            run(uv, 'pip', 'check', '--python', str(venv / 'bin/python'), env=environment)
            if service == 'submission':
                # One Chromium/headless-shell version; no Firefox/WebKit or browser image.
                browsers = NATIVE / 'browsers' / key
                run(str(venv / 'bin/python'), '-m', 'playwright', 'install', '--with-deps', '--only-shell', 'chromium',
                    env={**environment, 'PLAYWRIGHT_BROWSERS_PATH': str(browsers), 'DEBIAN_FRONTEND': 'noninteractive'})
            (venv / '.ready').touch()
    cache = directory / '.native/web/.next/cache'
    if cache.exists() and not cache.is_symlink():
        shutil.rmtree(cache)
    if not cache.exists() and not cache.is_symlink():
        cache.symlink_to(APP / 'runtime/web-cache', target_is_directory=True)
    (directory / 'native-runtime.json').write_text(json.dumps(runtime))
    # Releases are immutable root-owned source, readable by the service accounts.
    for parent, dirs, files in os.walk(directory, followlinks=False):
        Path(parent).chmod(0o755)
        for name in files:
            file = Path(parent) / name
            if not file.is_symlink():
                file.chmod(0o755 if file.stat().st_mode & 0o111 else 0o644)
    return runtime


def service_signature(directory: Path, service: str) -> str:
    digest = hashlib.sha256()
    root = directory / ('.native/web' if service == 'web' else f'services/{service}')
    for file in sorted(root.rglob('*')):
        if file.is_file() and not file.is_symlink() and 'cache' not in file.relative_to(root).parts and '__pycache__' not in file.parts:
            digest.update(file.relative_to(root).as_posix().encode() + b'\0' + file.read_bytes())
    return digest.hexdigest()


def configure_service(directory: Path, service: str, runtime: dict) -> None:
    if service == 'web':
        work = directory / '.native/web'
        command = f'/usr/local/bin/node {work}/server.js'
    else:
        work = directory / 'services' / service
        venv = NATIVE / 'envs' / f'{service}-{runtime["dependencies"][service]}'
        port = 8001 if service == 'worker' else 8002
        command = f'{venv}/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port {port}'
        if service == 'submission':
            command += ' --no-access-log'
    drop = SYSTEMD / f'exoplanet-world-{service}.service.d' / 'release.conf'
    drop.parent.mkdir(parents=True, exist_ok=True)
    browser = f'Environment=PLAYWRIGHT_BROWSERS_PATH={NATIVE}/browsers/{runtime["dependencies"]["submission"]}\n' if service == 'submission' else ''
    drop.write_text(f'[Service]\nWorkingDirectory={work}\nExecStart=\nExecStart={command}\n{browser}')


def promote(directory: Path, name: str) -> None:
    link = RELEASES / f'{name}.next'
    link.unlink(missing_ok=True)
    link.symlink_to(directory)
    link.replace(RELEASES / name)


def deploy(directory: Path, sha: str) -> None:
    current = RELEASES / 'current'
    previous = current.resolve() if current.is_symlink() else None
    if previous and not (previous / 'native-runtime.json').exists():
        raise RuntimeError('Current release has no native runtime manifest; operator review is required.')
    runtime = prepare_release(directory, sha)
    changed = [service for service in SERVICES if not previous or service_signature(directory, service) != service_signature(previous, service)]
    saved = {service: (SYSTEMD / f'exoplanet-world-{service}.service.d/release.conf').read_text()
             for service in changed if (SYSTEMD / f'exoplanet-world-{service}.service.d/release.conf').exists()}
    if changed:
        try:
            wait_until_idle(changed)
            hold_new_work(changed, 600)  # through the restart and its health check
            for service in changed:
                configure_service(directory, service, runtime)
            run('systemctl', 'daemon-reload')
            try:
                run('systemctl', 'restart', *(f'exoplanet-world-{service}.service' for service in changed), timeout=180)
                wait_healthy()
            except Exception:
                for service, content in saved.items():
                    (SYSTEMD / f'exoplanet-world-{service}.service.d/release.conf').write_text(content)
                if len(saved) == len(changed):
                    run('systemctl', 'daemon-reload')
                    run('systemctl', 'restart', *(f'exoplanet-world-{service}.service' for service in changed), timeout=180)
                    wait_healthy()
                raise
        finally:
            accept_new_work()
    else:
        wait_healthy()
    if previous and previous != directory:
        promote(previous, 'previous')
    promote(directory, 'current')
    prune_releases()
    print(f'Deployed native release {sha}; accounts, database, uploads and results preserved.', flush=True)


def prune_releases() -> None:
    # Only validated release directories; never follow runtime/cache symlinks.
    candidates = [path.resolve() for path in RELEASES.iterdir() if re.fullmatch('[a-f0-9]{40}', path.name)
                  and path.is_dir() and not path.is_symlink()]
    protected = {(RELEASES / name).resolve() for name in ('current', 'previous') if (RELEASES / name).is_symlink()}
    for service in SERVICES:
        file = SYSTEMD / f'exoplanet-world-{service}.service.d/release.conf'
        if file.exists():
            for sha in re.findall(re.escape(str(RELEASES)) + r'/([a-f0-9]{40})/', file.read_text()):
                protected.add((RELEASES / sha).resolve())
    keep = protected | set(sorted(candidates, key=lambda path: path.stat().st_mtime, reverse=True)[:KEEP_RELEASES])
    for path in candidates:
        if path not in keep:
            shutil.rmtree(path)
            print(f'Removed obsolete source release {path.name}.', flush=True)
    dependencies = set()
    browser_keys = set()
    for path in keep:
        record = path / 'native-runtime.json'
        if record.exists():
            runtime = json.loads(record.read_text())
            for service, key in runtime['dependencies'].items():
                if service in {'worker', 'submission'} and re.fullmatch('[a-f0-9]{20}', key):
                    dependencies.add(f'{service}-{key}')
                    if service == 'submission':
                        browser_keys.add(key)
    for root, pattern, names in [(NATIVE / 'envs', r'(worker|submission)-[a-f0-9]{20}', dependencies),
                                  (NATIVE / 'browsers', r'[a-f0-9]{20}', browser_keys)]:
        if root.exists():
            for path in root.iterdir():
                if re.fullmatch(pattern, path.name) and path.name not in names and path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
    # Bound stale incoming archives left by a terminated SSH/build process.
    for path in RELEASES.glob('incoming-*'):
        if re.fullmatch(r'incoming-[a-f0-9]{40}-[a-zA-Z0-9_-]+', path.name) and not path.is_symlink() and path.is_dir() and time.time() - path.stat().st_mtime > 86400:
            shutil.rmtree(path)


def maintenance() -> None:
    with (RELEASES / 'deploy.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Deployment active; retention deferred.')
            return
        prune_releases()
    run('journalctl', '--rotate')
    run('journalctl', '--vacuum-size=200M', '--vacuum-time=7d')


def main(command: str) -> None:
    operation, sha, digest = parse_command(command)
    if operation == 'probe':
        print(json.dumps({'receiver': 'exoplanet-world-native', 'configured': (APP / '.env').is_file(), 'site_healthy': healthy()}))
        return
    RELEASES.mkdir(mode=0o755, parents=True, exist_ok=True)
    with (RELEASES / 'deploy.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if shutil.disk_usage(RELEASES).free < 1024**3:
            raise RuntimeError('Less than 1 GiB disk headroom; deployment rejected before building or restarting.')
        with tempfile.TemporaryDirectory(prefix=f'incoming-{sha}-', dir=RELEASES) as temporary:
            staging = Path(temporary)
            archive = staging / 'source.tar.gz'
            checksum = hashlib.sha256()
            size = 0
            with archive.open('wb') as destination:
                while chunk := sys.stdin.buffer.read(1024**2):
                    size += len(chunk)
                    if size > MAX_ARCHIVE:
                        raise ValueError('Release archive is too large.')
                    checksum.update(chunk)
                    destination.write(chunk)
            if checksum.hexdigest() != digest:
                raise ValueError('Release archive checksum does not match.')
            validate_archive(archive)
            if operation == 'verify':
                print(f'Verified {sha}: restricted SSH, checksum, native artifact and release contents. No services changed.')
                return
            destination = RELEASES / sha
            if not destination.exists():
                source = staging / 'source'
                source.mkdir()
                with tarfile.open(archive, 'r:gz') as bundle:
                    bundle.extractall(source, filter='data')
                (source / '.env').symlink_to(APP / '.env')
                (source / 'runtime').symlink_to(APP / 'runtime', target_is_directory=True)
                source.rename(destination)
            deploy(destination, sha)


if __name__ == '__main__':
    try:
        os.umask(0o022)
        if len(sys.argv) != 2:
            raise ValueError('The receiver requires one command argument.')
        main(sys.argv[1])
    except Exception as error:
        print(f'Deployment stopped: {error}', file=sys.stderr, flush=True)
        sys.exit(1)
