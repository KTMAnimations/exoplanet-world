"""Build committed main natively and use the existing receiver without Actions."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time


class MainAdvanced(ValueError):
    pass

ROOT = Path(__file__).resolve().parent.parent
HEX = re.compile(r"[a-f0-9]{40}")
# The bootstrap is fixed code. SHA and archive bytes are separate inputs.
BOOTSTRAP = '''import pathlib,subprocess,sys,tarfile,tempfile
with tempfile.TemporaryDirectory(prefix="exoplanet-source-") as folder:
 root=pathlib.Path(folder)
 archive=root/"source.tar"
 with archive.open("wb") as out:
  while chunk:=sys.stdin.buffer.read(1024**2): out.write(chunk)
 source=root/"source";source.mkdir()
 with tarfile.open(archive) as bundle: bundle.extractall(source,filter="data")
 subprocess.run(["nice","-n","10",sys.executable,str(source/"scripts/manual-release.py"),"_build-native",sys.argv[1],str(archive)],check=True)
'''


def run(args, **options):
    return subprocess.run(args, check=True, **options)


def latest_main(repo=ROOT):
    run(["git", "fetch", "origin", "main"], cwd=repo, stdout=sys.stderr)
    sha = subprocess.check_output(["git", "rev-parse", "origin/main"], cwd=repo, text=True).strip()
    if not HEX.fullmatch(sha):
        raise ValueError("Could not identify committed origin/main")
    return sha


def export_source(repo, sha, output):
    if not HEX.fullmatch(sha):
        raise ValueError("Invalid commit")
    run(["git", "archive", "--format=tar", f"--output={output}", sha], cwd=repo)


def ssh_args(host, identity):
    if host.startswith("-") or not re.fullmatch(r"[A-Za-z0-9_.@:-]+", host):
        raise ValueError("Choose a valid SSH host")
    key = Path(identity).expanduser().resolve()
    if not key.is_file():
        raise ValueError("SSH identity file does not exist")
    return ["ssh", "-i", str(key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15",
            "-o", "ServerAliveInterval=30", host]


def receiver_module():
    spec = importlib.util.spec_from_file_location("release_receiver", ROOT / "scripts/deploy-release.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def release_identity(archive):
    receiver = receiver_module()
    if archive.stat().st_size > receiver.MAX_ARCHIVE:
        raise ValueError(f"Release is {archive.stat().st_size:,} bytes, exceeding the installed receiver's reviewed {receiver.MAX_ARCHIVE:,}-byte archive limit")
    receiver.validate_archive(archive)
    with tarfile.open(archive) as bundle:
        entry = next((member for member in bundle if member.isfile() and Path(member.name).as_posix() == '.native/web/release.json'), None)
        if entry is None:
            raise ValueError('Release manifest is not a file')
        manifest = json.load(bundle.extractfile(entry))
    sha = manifest.get("sha", "")
    if not HEX.fullmatch(sha) or manifest != {"sha": sha, "platform": "linux", "arch": "arm64"}:
        raise ValueError("Release must contain a native Linux ARM64 build of the committed revision")
    return sha


def digest(file):
    checksum = hashlib.sha256()
    with file.open('rb') as stream:
        while chunk := stream.read(1024**2):
            checksum.update(chunk)
    return checksum.hexdigest()


def build(args):
    sha = latest_main()
    if getattr(args, 'expected_sha', sha) != sha:
        raise MainAdvanced('Main advanced before the build started')
    destination = Path(args.output).expanduser().resolve()
    if destination.exists():
        if release_identity(destination) == sha:
            print(f'Reusing local release {sha}: {destination}', file=sys.stderr)
            return sha
        raise ValueError("Choose a new output file; an existing release will not be overwritten")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="exoplanet-release-") as folder:
        source = Path(folder) / 'source.tar'
        export_source(ROOT, sha, source)
        with tempfile.NamedTemporaryFile(dir=destination.parent, suffix='.partial', delete=False) as out:
            partial = Path(out.name)
            try:
                with source.open('rb') as incoming:
                    run(ssh_args(args.host, args.identity) + [shlex.join(['python3', '-c', BOOTSTRAP, sha])],
                        stdin=incoming, stdout=out)
                out.flush()
                if release_identity(partial) != sha:
                    raise ValueError("Builder returned the wrong revision")
                partial.replace(destination)
            finally:
                partial.unlink(missing_ok=True)
    print(f"Built {sha}: {destination}\nSHA256 {digest(destination)}")
    return sha


def send(args):
    archive = Path(args.archive).expanduser().resolve()
    sha = release_identity(archive)
    if sha != latest_main():
        raise MainAdvanced("Main advanced since this build. Build the latest committed main before deploying")
    checksum = digest(archive)
    # The unprivileged builder retained these exact bytes. The installed receiver
    # still independently checks the checksum and archive, using its normal stdin.
    remote = '''import hashlib,pathlib,subprocess,sys
sha,checksum,operation=sys.argv[1:]
archive=pathlib.Path.home()/'.cache/exoplanet-world-native-build/artifacts'/(sha+'.tar.gz')
if not archive.is_file(): sys.exit(44)
with archive.open('rb') as incoming:
 digest=hashlib.file_digest(incoming,'sha256').hexdigest()
 if digest!=checksum: sys.exit(44)
 incoming.seek(0)
 subprocess.run(['sudo','-n','/usr/local/sbin/exoplanet-world-deploy',operation+' '+sha+' '+checksum],stdin=incoming,check=True)
'''
    try:
        run(ssh_args(args.host, args.identity) + [shlex.join(['python3', '-c', remote, sha, checksum, args.command])])
        return
    except subprocess.CalledProcessError as error:
        if error.returncode != 44:
            raise
        print('Remote archive unavailable; uploading the verified local archive.', file=sys.stderr)
    operation = shlex.join([args.command, sha, digest(archive)])
    command = shlex.join(['sudo', '-n', '/usr/local/sbin/exoplanet-world-deploy', operation])
    with archive.open('rb') as incoming:
        run(ssh_args(args.host, args.identity) + [command], stdin=incoming)


@contextmanager
def build_lock(cache):
    cache.mkdir(parents=True, exist_ok=True)
    with (cache/'build.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Waiting for the active release build; identical revisions will reuse its archive.', file=sys.stderr, flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def inputs_digest(source, names, salt=''):
    checksum = hashlib.sha256(salt.encode())
    for name in sorted(names):
        path = source/name
        files = sorted(path.rglob('*')) if path.is_dir() else [path]
        for file in files:
            if file.is_file() and '__pycache__' not in file.parts and file.suffix != '.pyc':
                checksum.update(str(file.relative_to(source)).encode()+b'\0')
                checksum.update(bytes.fromhex(digest(file)))
    return checksum.hexdigest()


def cached_stage(source, cache, key, outputs, action):
    stored = cache/key
    receipt = stored/'files.json'
    if receipt.is_file():
        try:
            files = json.loads(receipt.read_text())
        except (ValueError, OSError):
            files = {}
        if files and all((stored/name).is_file() and digest(stored/name) == value for name, value in files.items()):
            for name in outputs:
                target = source/name
                if target.is_dir(): shutil.rmtree(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                if (stored/name).is_dir(): shutil.copytree(stored/name, target)
                else: shutil.copyfile(stored/name, target)
            print(f'Cache hit: {cache.name}', file=sys.stderr, flush=True)
            return
    started = time.monotonic()
    action()
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='stage-', dir=cache) as temporary:
        stage = Path(temporary)
        for name in outputs:
            target = stage/name; target.parent.mkdir(parents=True, exist_ok=True)
            if (source/name).is_dir(): shutil.copytree(source/name, target)
            else: shutil.copyfile(source/name, target)
        files = {str(file.relative_to(stage)): digest(file) for file in stage.rglob('*') if file.is_file()}
        (stage/'files.json').write_text(json.dumps(files))
        if stored.exists(): shutil.rmtree(stored)
        shutil.copytree(stage, stored)
    print(f'Built {cache.name}: {time.monotonic()-started:.1f}s', file=sys.stderr, flush=True)


def coordinated_release(args):
    cache = Path.home()/'.cache/exoplanet-world-release'/hashlib.sha256(args.host.encode()).hexdigest()[:16]
    with build_lock(cache):
        while True:
            sha = latest_main()
            receipt = cache/'deployed.json'
            if receipt.is_file() and json.loads(receipt.read_text()).get('sha') == sha and deployed_and_healthy(args, sha):
                print(f'Release {sha} was already deployed by the preceding release request.')
                return
            archive = cache/(sha+'.tar.gz')
            build_args = argparse.Namespace(**vars(args), output=str(archive), expected_sha=sha)
            operation = argparse.Namespace(host=args.host, identity=args.identity, archive=str(archive))
            try:
                built = build(build_args)
                operation.command = 'verify'; send(operation)
                operation.command = 'deploy'; send(operation)
            except MainAdvanced:
                print('Main advanced; rebuilding latest source with cached build stages.', file=sys.stderr, flush=True)
                continue
            if not deployed_and_healthy(args, built):
                raise ValueError('Deployment returned without the expected live revision and healthy services')
            receipt.write_text(json.dumps({'sha': built}))
            archives = sorted(cache.glob('*.tar.gz'), key=lambda p:p.stat().st_mtime, reverse=True)
            for old in archives[4:]: old.unlink()
            return


def deployed_and_healthy(args, sha):
    script = '''import json,pathlib,urllib.request
manifest=json.loads(pathlib.Path('/opt/exoplanet-world-releases/current/.native/web/release.json').read_text())
with urllib.request.urlopen('http://127.0.0.1:3000/api/health',timeout=15) as response:
 health=json.load(response)
print(json.dumps({'sha':manifest['sha'],'healthy':health.get('status')=='ok'}))
'''
    result = json.loads(subprocess.check_output(ssh_args(args.host, args.identity) + [shlex.join(['python3','-c',script])], text=True))
    return result.get('sha') == sha and result.get('healthy') is True


def require_build_space(cache):
    if shutil.disk_usage(cache).free < 3 * 1024**3:
        raise ValueError("Native builds need at least 3 GiB free; production data will not be removed")


def omit_duplicate_public_assets(release, frontend):
    """Web assets are served from the native frontend's public directory.

    Verify every source asset made it into that directory before omitting the
    redundant source copy. This only touches the temporary release package.
    """
    original = release/'public'
    if not original.exists():
        return
    for source in original.rglob('*'):
        if source.is_file():
            target = frontend/'public'/source.relative_to(original)
            if not target.is_file() or digest(source) != digest(target):
                raise ValueError('A source public asset is missing or changed in the native frontend')
    shutil.rmtree(original)


def omit_browser_build_intermediates(frontend):
    """The workspace HTML loads the hashed copies, not these build outputs."""
    browser = frontend/'public/browser'
    index = browser/'index.html'
    if not index.is_file():
        return
    html = index.read_text()
    verified = []
    for extension in ('js', 'css'):
        original = browser/('workspace.' + extension)
        if not original.is_file():
            continue
        match = re.search(r'/browser/(workspace-[a-f0-9]{16}\.' + extension + r')["\']', html)
        target = browser/match[1] if match else None
        if (not target or not target.is_file() or '/browser/' + original.name in html
                or digest(original) != digest(target)):
            raise ValueError('The browser workspace does not load an identical hashed build output')
        verified.append(original)
    saved = sum(file.stat().st_size for file in verified)
    for file in verified:
        file.unlink()
    print(f'Omitted {saved:,} bytes of duplicate browser build outputs', file=sys.stderr, flush=True)


def record_shared_service_inputs(release):
    # The receiver compares each service directory before deciding to restart.
    # Liverpool submission profiles are intentionally shared with the worker;
    # record that dependency without duplicating the scientific definitions.
    paths = ['services/worker/app/liverpool_metadata.py']
    destination = release/'services/submission/shared-inputs.json'
    destination.write_text(json.dumps({path: digest(release/path) for path in paths}, sort_keys=True) + '\n')


def native_build(sha, source_archive):
    archive = native_build_archive(sha, source_archive)
    # Release the build lock before transferring bytes, so slow clients cannot
    # block a newer build or another reader of this completed revision.
    with archive.open('rb') as stream:
        shutil.copyfileobj(stream, sys.stdout.buffer)


def native_build_archive(sha, source_archive):
    if not HEX.fullmatch(sha):
        raise ValueError("Invalid source revision")
    node = json.loads(subprocess.check_output(['node', '-p',
                      'JSON.stringify({platform:process.platform,arch:process.arch,major:process.versions.node.split(".")[0]})'], text=True))
    if node.get('platform') != 'linux' or node.get('arch') != 'arm64' or node.get('major') not in {'22','24'}:
        raise ValueError("The native builder requires Linux ARM64 and Node 22 or 24")
    cache = Path.home()/'.cache/exoplanet-world-native-build'
    with build_lock(cache), tempfile.TemporaryDirectory(prefix='release-', dir=cache) as folder:
        artifacts = cache/'artifacts'; artifacts.mkdir(exist_ok=True)
        completed = artifacts/(sha+'.tar.gz')
        checksum_file = artifacts/(sha+'.sha256')
        if completed.is_file() and checksum_file.is_file() and digest(completed) == checksum_file.read_text():
            if release_identity(completed) == sha:
                print(f'Reusing completed native release {sha}', file=sys.stderr, flush=True)
                return completed
        require_build_space(cache)
        work = Path(folder)
        source = work/'source'; source.mkdir()
        with tarfile.open(source_archive) as bundle:
            bundle.extractall(source, filter='data')
        env = {key:value for key,value in os.environ.items() if key in {'PATH','HOME','LANG','LC_ALL','TMPDIR','TZ'}}
        env.update(NEXT_TELEMETRY_DISABLED='1', NPM_CONFIG_USERCONFIG='/dev/null',
                   NPM_CONFIG_CACHE=str(cache/'npm'))
        run([sys.executable, 'scripts/audit-lco-instruments.py', '--offline'], cwd=source, env=env, stdout=sys.stderr)
        dependency_key = hashlib.sha256(f'node{node["major"]}-linux-arm64\0'.encode()+(source/'package.json').read_bytes()
                                         +(source/'package-lock.json').read_bytes()).hexdigest()
        dependencies = cache/'dependencies'/dependency_key
        dependencies.mkdir(parents=True, exist_ok=True)
        if not (dependencies/'.ready').exists():
            for name in ('package.json','package-lock.json'):
                shutil.copyfile(source/name, dependencies/name)
            run(['npm','ci','--include=dev'], cwd=dependencies, env=env, stdout=sys.stderr)
            (dependencies/'.ready').touch()
        require_build_space(cache)
        shutil.copytree(dependencies/'node_modules', source/'node_modules', symlinks=True, copy_function=os.link)
        downloads = cache/'browser-downloads'; downloads.mkdir(exist_ok=True)
        (source/'.browser-build').symlink_to(downloads, target_is_directory=True)
        def execute(command):
            run(command, cwd=source, env=env, stdout=sys.stderr)
        helper_key = inputs_digest(source, ['src', 'services/local_runner', 'services/worker', 'scripts/build-local-runner.mjs',
            'scripts/package-local-runner.py', 'docs/local-execution.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md'], dependency_key)
        cached_stage(source, cache/'helper', helper_key, ['public/downloads/exoplanet-world-local.zip'],
                     lambda: execute(['node','scripts/build-local-runner.mjs']))
        science_key = inputs_digest(source, ['services/browser_runner', 'services/worker/app',
            'scripts/build-browser-runner.mjs', 'scripts/package-browser-python.py',
            'scripts/browser_discovery_sources.py', 'scripts/browser_moons_sources.py',
            'scripts/generate-alignment-median.py', 'scripts/build-science-bytecode.mjs'], dependency_key)
        cached_stage(source, cache/'science', science_key, ['public/browser'],
                     lambda: execute(['node','scripts/build-browser-runner.mjs','--science-only']))
        execute(['node','scripts/build-browser-runner.mjs','--assets-only'])
        next_cache = cache/'next'/dependency_key
        if next_cache.is_dir():
            shutil.copytree(next_cache, source/'.next/cache', dirs_exist_ok=True)
        started = time.monotonic()
        execute(['node','node_modules/next/dist/bin/next','build'])
        if (source/'.next/cache').is_dir():
            if next_cache.exists(): shutil.rmtree(next_cache)
            shutil.copytree(source/'.next/cache', next_cache)
        print(f'Next.js build: {time.monotonic()-started:.1f}s', file=sys.stderr, flush=True)
        run(['node','scripts/package-native-web.mjs',sha], cwd=source, env=env, stdout=sys.stderr)
        release = work/'release'; release.mkdir()
        with tarfile.open(source_archive) as bundle:
            bundle.extractall(release, filter='data')
        record_shared_service_inputs(release)
        frontend = release/'.native/web'; frontend.mkdir(parents=True)
        with tarfile.open(source/'native-web.tar.gz') as bundle:
            if any(not (member.isdir() or member.isfile()) for member in bundle):
                raise ValueError('The native frontend contains an archive link')
            bundle.extractall(frontend, filter='data')
        # Compiled wheels are build inputs already included in the verified
        # public/browser/python.zip. Next can trace another copy into its
        # standalone tree. Omit both redundant copies from the release while
        # preserving the original build workspace, manifests and runtime ZIP.
        for directory in (release, frontend):
            for wheel in (directory/'services/browser_runner/wheels').glob('*.whl'):
                wheel.unlink()
        omit_duplicate_public_assets(release, frontend)
        omit_browser_build_intermediates(frontend)
        archive = work/'release.tar.gz'
        with tarfile.open(archive, 'w:gz', dereference=True) as bundle:
            bundle.add(release, arcname='.')
        print(f'Release archive: {archive.stat().st_size / 1024**2:.2f} MiB; '
              f'headroom: {(receiver_module().MAX_ARCHIVE - archive.stat().st_size) / 1024**2:.2f} MiB',
              file=sys.stderr, flush=True)
        if release_identity(archive) != sha:
            raise ValueError('Native build revision mismatch')
        archive.replace(completed)
        checksum_file.write_text(digest(completed))
        # Only old dependency caches owned by this builder; never runtime data.
        others = sorted((path for path in (cache/'dependencies').iterdir() if path != dependencies
                         and re.fullmatch('[a-f0-9]{64}', path.name) and not path.is_symlink()),
                        key=lambda path:path.stat().st_mtime, reverse=True)
        for old in others[1:]:
            shutil.rmtree(old)
        # Only disposable build caches, never the application or runtime data.
        for category, keep in [('artifacts', 4), ('helper', 2), ('science', 2), ('next', 2)]:
            directory = cache/category
            entries = sorted((p for p in directory.glob('*') if re.fullmatch(r'[a-f0-9]{64}' if category != 'artifacts'
                             else r'[a-f0-9]{40}\.tar\.gz', p.name)), key=lambda p:p.stat().st_mtime, reverse=True)
            for old in entries[keep:]:
                if old.is_dir(): shutil.rmtree(old)
                else:
                    old.unlink()
                    old.with_suffix('').with_suffix('.sha256').unlink(missing_ok=True)
        return completed


def main():
    if len(sys.argv) == 4 and sys.argv[1] == '_build-native':
        native_build(sys.argv[2], Path(sys.argv[3]))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('build','verify','deploy','release'):
        command = commands.add_parser(name)
        command.add_argument('--host', required=True, help='Operator SSH account with native Node 22/24 and receiver sudo access')
        command.add_argument('--identity', required=True, help='Private operator SSH key; never included in source or release')
        if name != 'release':
            command.add_argument('--output' if name == 'build' else '--archive', required=True)
    args = parser.parse_args()
    if args.command == 'release': coordinated_release(args)
    elif args.command == 'build': build(args)
    else: send(args)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Manual release stopped: {error}', file=sys.stderr)
        sys.exit(1)
