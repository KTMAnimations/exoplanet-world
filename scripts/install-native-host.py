#!/usr/bin/env python3
"""Operator-only native host preparation. Never called by the deploy SSH key."""
import argparse
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import shlex
import shutil
import subprocess
import tarfile
import time
import urllib.parse
import urllib.request

APP = Path('/opt/exoplanet-world')
NATIVE = Path('/opt/exoplanet-world-native')
CONFIG = Path('/etc/exoplanet-world')
RELEASES = Path('/opt/exoplanet-world-releases')
CONTAINERS = [f'exoplanet-world-{service}-1' for service in ('web', 'worker', 'submission', 'postgres')]


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def private_file(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(0o600)


def read_environment(path):
    result = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, value = line.removeprefix('export ').split('=', 1)
        value = value.strip()
        if value.startswith(('"', "'")):
            values = shlex.split(value)
            if len(values) != 1:
                raise ValueError('Invalid quoted environment setting')
            value = values[0]
        result[key.strip()] = value
    return result


def canonical_environment(values):
    """Read historical private settings; write the current project namespace."""
    result = {key: value for key, value in values.items() if not key.startswith('EXORELAY_')}
    for key, value in values.items():
        if key.startswith('EXORELAY_'):
            result.setdefault(key.replace('EXORELAY_', 'EXOPLANET_WORLD_', 1), value)
    return result


def environment_file(path, values):
    # systemd EnvironmentFile supports double quotes, without shell expansion.
    def quote(value):
        return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'
    private_file(path, ''.join(f'{key}={quote(value)}\n' for key, value in values.items()))


def prepare():
    env = {**os.environ, 'DEBIAN_FRONTEND': 'noninteractive'}
    run('apt-get', 'update', env=env)
    run('apt-get', 'install', '-y', '--no-install-recommends', 'python3-venv', 'build-essential', 'git',
        'ca-certificates', 'curl', 'postgresql-common', env=env)
    key = Path('/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc')
    key.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen('https://www.postgresql.org/media/keys/ACCC4CF8.asc', timeout=30) as response:
        key.write_bytes(response.read())
    Path('/etc/apt/sources.list.d/pgdg.sources').write_text(
        'Types: deb\nURIs: https://apt.postgresql.org/pub/repos/apt\nSuites: noble-pgdg\n'
        'Architectures: arm64\nComponents: main\nSigned-By: ' + str(key) + '\n')
    run('apt-get', 'update', env=env)
    run('apt-get', 'install', '-y', '--no-install-recommends', 'postgresql-17', 'postgresql-client-17', env=env)
    NATIVE.mkdir(parents=True, exist_ok=True)
    tools = NATIVE / 'tools'
    if not (tools / 'bin/uv').exists():
        run('python3', '-m', 'venv', str(tools))
        run(str(tools / 'bin/pip'), 'install', '--no-cache-dir', 'uv==0.12.22')
    python_env = {**env, 'UV_PYTHON_INSTALL_DIR': str(NATIVE / 'python'), 'UV_NO_CACHE': '1'}
    run(str(tools / 'bin/uv'), 'python', 'install', '3.11', env=python_env)
    # Services execute this shared interpreter, but cannot modify it.
    for parent, directories, files in os.walk(NATIVE / 'python'):
        Path(parent).chmod(0o755)
    try:
        grp.getgrnam('exoplanet-world')
    except KeyError:
        run('groupadd', '--system', 'exoplanet-world')
    for service in ('web', 'worker', 'submission'):
        user = f'exo-{service}'
        try:
            pwd.getpwnam(user)
        except KeyError:
            run('useradd', '--system', '--gid', 'exoplanet-world', '--home-dir',
                str(APP / 'runtime' / f'{service}-cache'), '--shell', '/usr/sbin/nologin', user)
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    run('pg_conftool', '17', 'main', 'set', 'listen_addresses', 'localhost')
    run('systemctl', 'restart', 'postgresql@17-main')
    print('Native Python and PostgreSQL prepared; the Docker application has not been changed.')


def postgres(sql, *, docker=False, database='exorelay'):
    command = (['docker', 'exec', '-i', CONTAINERS[-1], 'psql', '-U', 'exorelay'] if docker else
               ['runuser', '-u', 'postgres', '--', '/usr/bin/psql'])
    # SQL may contain a database password; never put it in argv or print stderr.
    result = subprocess.run([*command, '-d', database, '-At', '-v', 'ON_ERROR_STOP=1'],
                            input=sql, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError('PostgreSQL operation failed; private SQL was not logged.')
    return result.stdout.strip()


def database_snapshot(docker=False):
    tables = postgres("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename;", docker=docker).splitlines()
    record = {}
    for table in tables:
        if not re.fullmatch('[a-z_]+', table):
            raise RuntimeError('Unexpected database table name')
        value = postgres(f"SET TIME ZONE 'UTC'; SELECT count(*), md5(COALESCE(string_agg(row_to_json(t)::text,'' ORDER BY row_to_json(t)::text),'')) FROM {table} t;", docker=docker)
        count, digest = value.splitlines()[-1].split('|')
        record[table] = {'rows': int(count), 'digest': digest}
    return record


def docker_active():
    count = int(postgres("SELECT count(*) FROM jobs WHERE state IN ('uploading','queued','running') OR submission->>'state'='submitting';", docker=True))
    import sqlite3
    with sqlite3.connect(f'file:{APP}/runtime/work/jobs.sqlite3?mode=ro', uri=True) as connection:
        count += connection.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]
    receiver = runpy.run_path('/usr/local/sbin/exoplanet-world-deploy')
    count += receiver['active_plate_solves'](APP / 'runtime/work')
    return count


def install_configuration(release):
    source = canonical_environment(read_environment(APP / '.env'))
    password = source.get('EXOPLANET_WORLD_POSTGRES_PASSWORD')
    if not password:
        raise RuntimeError('Explicit production database password required')
    common = {'EXOPLANET_WORLD_DATA_ROOT': str(APP / 'runtime/data'), 'EXOPLANET_WORLD_WORK_ROOT': str(APP / 'runtime/work')}
    keys = {'web': ['NEXT_PUBLIC_APP_URL', 'EXOPLANET_WORLD_SESSION_SECRET',
                    'EXOPLANET_WORLD_WORKER_TOKEN', 'EXOPLANET_WORLD_SUBMISSION_TOKEN', 'EXOPLANET_WORLD_MAX_UPLOAD_BYTES'],
            'worker': ['EXOPLANET_WORLD_WORKER_TOKEN', 'ASTROMETRY_API_KEY', 'EXOPLANET_WORLD_JOB_TIMEOUT',
                       'EXOPLANET_WORLD_MAX_ARCHIVE_FILES', 'EXOPLANET_WORLD_MAX_UNPACKED_BYTES', 'EXOPLANET_WORLD_WORKER_CONCURRENCY'],
            'submission': ['EXOPLANET_WORLD_SUBMISSION_TOKEN']}
    for service, allowed in keys.items():
        values = {**common, **{key: source[key] for key in allowed if key in source}}
        if service == 'web':
            values.update(DATABASE_URL=f'postgresql://exorelay:{urllib.parse.quote(password, safe="")}@127.0.0.1:5432/exorelay',
                          EXOPLANET_WORLD_WORKER_URL='http://127.0.0.1:8001', EXOPLANET_WORLD_SUBMISSION_URL='http://127.0.0.1:8002', PORT='3001')
        environment_file(CONFIG / f'{service}.env', values)
    for file in (release / 'deploy/systemd').glob('*'):
        shutil.copyfile(file, Path('/etc/systemd/system') / file.name)
    run('install', '-o', 'root', '-g', 'root', '-m', '0755', str(release / 'scripts/native-maintenance.py'),
        '/usr/local/sbin/exoplanet-world-maintenance')
    journal = Path('/etc/systemd/journald.conf.d/exoplanet-world-storage.conf')
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text('[Journal]\nSystemMaxUse=200M\nRuntimeMaxUse=50M\nMaxRetentionSec=7day\n')
    run('systemctl', 'restart', 'systemd-journald')


def runtime_permissions():
    group = grp.getgrnam('exoplanet-world').gr_gid
    for directory, service in [('data', 'web'), ('work', 'worker'), ('web-cache', 'web'),
                               ('worker-cache', 'worker'), ('submission-cache', 'submission')]:
        root = APP / 'runtime' / directory
        root.mkdir(parents=True, exist_ok=True)
        owner = pwd.getpwnam(f'exo-{service}').pw_uid
        for parent, directories, files in os.walk(root, followlinks=False):
            path = Path(parent)
            os.chown(path, owner, group)
            path.chmod(0o2750)
            for name in files:
                file = path / name
                if not file.is_symlink():
                    os.chown(file, owner, group)
                    file.chmod(0o640)
    # Earlier EXOTIC initialization files contain these container-era paths.
    # Keep their meaning without changing a single scientific input or coordinate.
    for alias, target in [('/data', APP / 'runtime/data'), ('/work', APP / 'runtime/work')]:
        path = Path(alias)
        if path.is_symlink() and path.resolve() == target.resolve():
            continue
        if path.exists() or path.is_symlink():
            raise RuntimeError(f'{alias} already exists and is not the expected runtime alias')
        path.symlink_to(target, target_is_directory=True)
    APP.chmod(0o755)
    (APP / 'runtime').chmod(0o755)
    RELEASES.chmod(0o755)
    NATIVE.chmod(0o755)


def cutover(sha):
    if not re.fullmatch('[a-f0-9]{40}', sha or ''):
        raise ValueError('Pass the CI-staged commit SHA')
    receiver = runpy.run_path('/usr/local/sbin/exoplanet-world-deploy')
    release = RELEASES / sha
    runtime = json.loads((release / 'native-runtime.json').read_text())
    if runtime['sha'] != sha or not (CONFIG / 'migration-pending').exists():
        raise RuntimeError('A CI-staged native release and migration marker are required')
    with (RELEASES / 'deploy.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if docker_active():
            raise RuntimeError('Live work is active; cutover has not started')
        exists = postgres("SELECT count(*) FROM pg_database WHERE datname='exorelay';", database='postgres')
        if exists != '0' and database_snapshot() != database_snapshot(docker=True):
            raise RuntimeError('Native app database already exists and differs; refuse to overwrite it')
        for alias, target in [('/data', APP / 'runtime/data'), ('/work', APP / 'runtime/work')]:
            if Path(alias).exists() and Path(alias).resolve() != target.resolve():
                raise RuntimeError('An incompatible runtime alias exists')
        backup = Path('/opt/exoplanet-world-backups') / f'native-migration-{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}'
        backup.mkdir(mode=0o700, parents=True)
        run('docker', 'stop', CONTAINERS[0])
        if docker_active():
            run('docker', 'start', CONTAINERS[0])
            raise RuntimeError('New work arrived at cutover; retry after it finishes')
        run('docker', 'stop', *CONTAINERS[1:3])
        ownership = {}
        for base in ('data', 'work', 'quarantine'):
            root = APP / 'runtime' / base
            for path in [root, *root.rglob('*')]:
                if not path.is_symlink():
                    stat = path.stat()
                    ownership[str(path)] = (stat.st_uid, stat.st_gid, stat.st_mode & 0o7777)
        try:
            original = database_snapshot(docker=True)
            dump = backup / 'database.dump'
            with dump.open('wb') as destination:
                run('docker', 'exec', CONTAINERS[-1], 'pg_dump', '-U', 'exorelay', '-d', 'exorelay',
                    '-Fc', '--no-owner', '--no-acl', stdout=destination)
            dump.chmod(0o600)
            with tarfile.open(backup / 'runtime.tar.gz', 'w:gz') as bundle:
                for directory in ('data', 'work', 'quarantine'):
                    bundle.add(APP / 'runtime' / directory, arcname=directory, recursive=True)
            originals = {str(file.relative_to(APP / 'runtime')): hashlib.sha256(file.read_bytes()).hexdigest()
                         for base in ('data', 'work') for file in (APP / 'runtime' / base).rglob('*')
                         if file.is_file() and not file.is_symlink() and '.sqlite3' not in file.name}
            shutil.copyfile(APP / '.env', backup / 'private.env')
            (backup / 'private.env').chmod(0o600)
            private_file(backup / 'runtime-permissions.json', json.dumps(ownership))
            password = canonical_environment(read_environment(APP / '.env')).get('EXOPLANET_WORLD_POSTGRES_PASSWORD', '')
            if not password:
                raise RuntimeError('Missing private database password')
            safe_password = password.replace("'", "''")
            if exists == '0':
                role = postgres("SELECT count(*) FROM pg_roles WHERE rolname='exorelay';", database='postgres')
                operation = 'CREATE' if role == '0' else 'ALTER'
                postgres(f"{operation} ROLE exorelay LOGIN PASSWORD '{safe_password}';", database='postgres')
                run('runuser', '-u', 'postgres', '--', 'createdb', '-O', 'exorelay', 'exorelay')
                # Feed stdin: postgres must not traverse the root-only backup directory.
                with dump.open('rb') as source:
                    run('runuser', '-u', 'postgres', '--', '/usr/bin/pg_restore', '--exit-on-error',
                        '--no-owner', '--no-acl', '--role=exorelay', '-d', 'exorelay', stdin=source)
            restored = database_snapshot()
            if restored != original:
                raise RuntimeError('Database row counts/content hashes did not match; refusing cutover')
            cache = APP / 'runtime/worker-cache'
            if not cache.exists():
                shutil.copytree('/var/lib/docker/volumes/exoplanet-world_exorelay-worker-cache/_data', cache)
            runtime_permissions()
            if any(hashlib.sha256((APP / 'runtime' / name).read_bytes()).hexdigest() != digest for name, digest in originals.items()):
                raise RuntimeError('Original upload or scientific artifact changed during migration')
            install_configuration(release)
            for service in receiver['SERVICES']:
                receiver['configure_service'](release, service, runtime)
            run('systemctl', 'daemon-reload')
            services = [f'exoplanet-world-{service}.service' for service in receiver['SERVICES']]
            run('systemctl', 'enable', *services, 'exoplanet-world-maintenance.timer')
            run('systemctl', 'start', *services)
            deadline = time.monotonic() + 120
            while True:
                try:
                    with urllib.request.urlopen('http://127.0.0.1:3001/api/health', timeout=5) as response:
                        if json.load(response).get('status') == 'ok':
                            break
                except (OSError, ValueError):
                    pass
                if time.monotonic() > deadline:
                    raise RuntimeError('Native staging health check failed')
                time.sleep(2)
            # Real Chromium launch/render, without contacting or submitting to AAVSO.
            venv = NATIVE / 'envs' / f'submission-{runtime["dependencies"]["submission"]}'
            smoke = 'import asyncio; from playwright.async_api import async_playwright\nasync def test():\n async with async_playwright() as p:\n  b=await p.chromium.launch(headless=True,args=["--disable-dev-shm-usage"]); page=await b.new_page(); await page.set_content("<title>native-smoke</title>"); assert await page.title()=="native-smoke"; await b.close()\nasyncio.run(test())'
            run('runuser', '-u', 'exo-submission', '--', str(venv / 'bin/python'), '-c', smoke,
                env={**os.environ, 'PLAYWRIGHT_BROWSERS_PATH': str(NATIVE / 'browsers' / runtime['dependencies']['submission'])})
            web_values = read_environment(CONFIG / 'web.env')
            web_values['PORT'] = '3000'
            environment_file(CONFIG / 'web.env', web_values)
            run('systemctl', 'restart', 'exoplanet-world-web.service')
            receiver['wait_healthy']()
            receiver['promote'](release, 'current')
            (CONFIG / 'migration-pending').unlink()
            private_file(backup / 'verification.json', json.dumps({'sha': sha, 'database': original, 'original_files': originals, 'dump_sha256': hashlib.sha256(dump.read_bytes()).hexdigest()}, indent=2))
            private_file(CONFIG / 'migration-complete.json', json.dumps({'sha': sha, 'backup': str(backup)}))
            run('docker', 'stop', CONTAINERS[-1])
            run('systemctl', 'start', 'exoplanet-world-maintenance.timer')
            print(json.dumps({'native_healthy': True, 'database_verified': True, 'table_counts': {key: value['rows'] for key, value in restored.items()}, 'backup': str(backup)}))
        except Exception:
            # Old PostgreSQL volume is intact. Keep it as the recovery source.
            subprocess.run(['systemctl', 'stop', *(f'exoplanet-world-{service}.service' for service in ('web','worker','submission'))])
            for name, (owner, group, mode) in ownership.items():
                path = Path(name)
                if path.exists() and not path.is_symlink():
                    os.chown(path, owner, group)
                    path.chmod(mode)
            run('docker', 'start', *CONTAINERS)
            print('Native cutover failed; Docker services restored and migration backups preserved.')
            raise


def retire_docker(*, include_news_scraper=False):
    if not (CONFIG / 'migration-complete.json').exists() or (CONFIG / 'migration-pending').exists():
        raise RuntimeError('Verified native cutover required before removing Docker')
    receiver = runpy.run_path('/usr/local/sbin/exoplanet-world-deploy')
    if not receiver['healthy']():
        raise RuntimeError('Native application must be healthy before removing Docker')
    running = subprocess.check_output(['docker', 'ps', '-q'], text=True).strip()
    if running:
        raise RuntimeError('Docker still has running containers; refusing retirement')
    names = subprocess.check_output(['docker', 'volume', 'ls', '-q'], text=True).splitlines()
    approved_news = {'news-scraper_model-cache', 'news-scraper_opensearch-data', 'news-scraper_postgres-data',
                     'news-scraper_redis-data', 'news-scraper_redpanda-data'} if include_news_scraper else set()
    if any(not (name.startswith('exoplanet-world_') or name.startswith('exorelay_') or name in approved_news) for name in names):
        raise RuntimeError('Unrelated Docker volumes found; operator review required')
    containers = subprocess.check_output(['docker', 'ps', '-a', '--format', '{{.Names}}'], text=True).splitlines()
    if set(containers) - set(CONTAINERS):
        raise RuntimeError('Unrelated Docker containers found; operator review required')
    backup = Path(json.loads((CONFIG / 'migration-complete.json').read_text())['backup'])
    archive = backup / 'retired-docker-volumes.tar.gz'
    with tarfile.open(archive, 'w:gz') as bundle:
        for name in names:
            mount = subprocess.check_output(['docker', 'volume', 'inspect', name, '--format', '{{.Mountpoint}}'], text=True).strip()
            path = Path(mount)
            if not path.is_relative_to('/var/lib/docker/volumes') or path.name != '_data':
                raise RuntimeError('Unexpected volume mount; refusing cleanup')
            bundle.add(path, arcname=name, recursive=True)
    archive.chmod(0o600)
    with tarfile.open(archive, 'r:gz') as bundle:
        if not bundle.getmembers() and names:
            raise RuntimeError('Volume backup verification failed')
    run('docker', 'rm', *containers)
    if names:
        run('docker', 'volume', 'rm', *names)
    run('docker', 'system', 'prune', '--all', '--force')
    run('systemctl', 'disable', '--now', 'docker.service', 'docker.socket', 'containerd.service')
    installed = subprocess.check_output(['dpkg-query', '-W', '-f=${binary:Package}\n'], text=True).splitlines()
    packages = [name for name in ('docker-ce','docker-ce-cli','docker-buildx-plugin','docker-compose-plugin',
                                  'docker-ce-rootless-extras','containerd.io') if name in installed]
    if packages:
        run('apt-get', 'purge', '-y', *packages, env={**os.environ, 'DEBIAN_FRONTEND':'noninteractive'})
    docker_repository = Path('/etc/apt/sources.list.d/docker.list')
    if docker_repository.exists():
        shutil.copyfile(docker_repository, backup / 'docker-apt.list')
        docker_repository.unlink()
    # These are exact, validated retired engine roots; all volume contents are backed up.
    for path in (Path('/var/lib/docker'), Path('/var/lib/containerd')):
        if path.exists() and not path.is_symlink():
            if os.path.ismount(path) or any(str(path) + '/' in line.split()[4] for line in Path('/proc/self/mountinfo').read_text().splitlines()):
                raise RuntimeError('Docker storage still mounted; refusing removal')
            shutil.rmtree(path)
    run('apt-get', 'clean')
    receiver['maintenance']()
    print('Docker retired. Old databases/volumes remain recoverable in the private migration backup.')
    run('df', '-h', '/')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['prepare', 'cutover', 'retire-docker'])
    parser.add_argument('sha', nargs='?')
    parser.add_argument('--include-news-scraper', action='store_true', help='Operator approval: back up the five known inactive news-scraper volumes too')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Run this reviewed operator script with sudo.')
    os.umask(0o077)
    if args.operation == 'prepare':
        prepare()
    elif args.operation == 'cutover':
        cutover(args.sha)
    else:
        retire_docker(include_news_scraper=args.include_news_scraper)
