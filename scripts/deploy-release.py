#!/usr/bin/env python3
"""Root-owned, forced-command receiver for this repository's deployment SSH key.

Installed separately at /usr/local/sbin/exoplanet-world-deploy. The SSH key
cannot execute arbitrary host commands, access a shell, or forward ports.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

APP = Path('/opt/exoplanet-world')
RELEASES = Path('/opt/exoplanet-world-releases')
PROJECT = 'exoplanet-world'
SERVICES = ('worker', 'submission', 'web')
MAX_ARCHIVE = 100 * 1024**2
MAX_EXTRACTED = 250 * 1024**2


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
        if not members or len(members) > 10_000 or sum(item.size for item in members) > MAX_EXTRACTED:
            raise ValueError('Release exceeds archive limits.')
        names = set()
        for item in members:
            path = PurePosixPath(item.name)
            if path.is_absolute() or '..' in path.parts or not path.parts or not (item.isfile() or item.isdir()):
                raise ValueError('Release contains an unsafe path or link.')
            if path.parts[0] in {'runtime', 'data', 'work', '.git', 'node_modules', '.next'}:
                raise ValueError('Private data or build output must not be included in a release.')
            if any(part.startswith('.env') and part != '.env.example' for part in path.parts):
                raise ValueError('Private environment files must not be included in a release.')
            names.add(item.name)
        if not {'docker-compose.yml', 'Dockerfile', 'package.json', 'package-lock.json'}.issubset(names):
            raise ValueError('Release is missing required application files.')


def run(*args: str, capture: bool = False, timeout: int = 2400) -> str:
    result = subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE if capture else None, timeout=timeout)
    return result.stdout.strip() if capture else ''


def compose(directory: Path, *arguments: str, capture: bool = False) -> str:
    args = ['docker', 'compose', '-p', PROJECT, '--project-directory', str(directory),
            '--env-file', str(APP / '.env'), '-f', str(directory / 'docker-compose.yml')]
    override = directory / 'deploy-images.json'
    if override.exists():
        args.extend(['-f', str(override)])
    return run(*args, *arguments, capture=capture)


def active_jobs() -> int:
    # Fail closed: do not restart services when database/worker activity cannot
    # be determined. Include uploads, scientific jobs, and AAVSO submissions.
    result = run('docker', 'exec', f'{PROJECT}-postgres-1', 'psql', '-U', 'exorelay', '-d', 'exorelay', '-Atc',
                 "SELECT count(*) FROM jobs WHERE state IN ('uploading','queued','running') OR submission->>'state' = 'submitting'",
                 capture=True, timeout=15)
    count = int(result)
    database = APP / 'runtime/work/jobs.sqlite3'
    if database.exists():
        import sqlite3
        with sqlite3.connect(f'file:{database}?mode=ro', uri=True) as connection:
            count += connection.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]
    return count


def wait_until_idle() -> None:
    deadline = time.monotonic() + 30 * 60
    while active_jobs():
        if time.monotonic() >= deadline:
            raise RuntimeError('Users are still processing data. Deployment deferred; rerun after their jobs finish.')
        print('Waiting for active uploads, reductions or submissions before restarting services.', flush=True)
        time.sleep(20)


def healthy() -> bool:
    try:
        with urllib.request.urlopen('http://127.0.0.1:3000/api/health', timeout=15) as response:
            data = json.load(response)
            return response.status == 200 and data.get('status') == 'ok'
    except (OSError, ValueError):
        return False


def deploy(directory: Path, sha: str) -> None:
    current_link = RELEASES / 'current'
    previous = current_link.resolve() if current_link.is_symlink() else APP
    override = {'services': {service: {'image': f'exoplanet-world-{service}:{sha}'} for service in SERVICES}}
    (directory / 'deploy-images.json').write_text(json.dumps(override))
    before = {service: run('docker', 'inspect', f'{PROJECT}-{service}-1', '--format', '{{.Image}}', capture=True) for service in SERVICES}
    print(f'Building release {sha}; the existing site continues serving requests.', flush=True)
    compose(directory, 'build', *SERVICES)
    changed = [service for service in SERVICES if run('docker', 'image', 'inspect', f'exoplanet-world-{service}:{sha}',
                                                     '--format', '{{.Id}}', capture=True) != before[service]]
    if not changed:
        print('Container images are unchanged; no restart needed.', flush=True)
    else:
        wait_until_idle()
        # A submission-service restart discards in-memory AAVSO sign-ins. Only
        # recreate it when its actual image changed, not for frontend updates.
        print('Updating services: ' + ', '.join(changed), flush=True)
        try:
            compose(directory, 'up', '-d', '--no-deps', '--no-build', '--wait', '--wait-timeout', '180', *changed)
            if not healthy():
                raise RuntimeError('Application health check failed.')
        except Exception:
            print('Deployment failed; restoring previous container images.', flush=True)
            rollback = {'services': {service: {'image': before[service]} for service in SERVICES}}
            rollback_file = previous / 'deploy-rollback.json'
            rollback_file.write_text(json.dumps(rollback))
            base = ['docker', 'compose', '-p', PROJECT, '--project-directory', str(previous), '--env-file', str(APP / '.env'),
                    '-f', str(previous / 'docker-compose.yml'), '-f', str(rollback_file)]
            try:
                run(*base, 'up', '-d', '--no-deps', '--no-build', '--wait', '--wait-timeout', '180', *changed)
                if not healthy():
                    print('Rollback also failed its health check. Operator intervention required.', flush=True)
            finally:
                rollback_file.unlink(missing_ok=True)
            raise
    if not healthy():
        raise RuntimeError('Site health check failed; this release was not promoted.')
    next_link = RELEASES / 'current.next'
    next_link.unlink(missing_ok=True)
    next_link.symlink_to(directory)
    next_link.replace(current_link)
    print(f'Deployed {sha}; database, uploads, results and private environment preserved.', flush=True)


def main(command: str) -> None:
    operation, sha, digest = parse_command(command)
    if operation == 'probe':
        print(json.dumps({'receiver': 'exoplanet-world', 'configured': (APP / '.env').is_file(), 'site_healthy': healthy()}))
        return
    RELEASES.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (RELEASES / 'deploy.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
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
                print(f'Verified {sha}: restricted SSH, checksum and release contents. No application services changed.')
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
        if len(sys.argv) != 2:
            raise ValueError('The deployment receiver requires one command argument.')
        main(sys.argv[1])
    except Exception as error:
        # Never log environment values, archive contents or credentials.
        print(f'Deployment stopped: {error}', file=sys.stderr, flush=True)
        sys.exit(1)
