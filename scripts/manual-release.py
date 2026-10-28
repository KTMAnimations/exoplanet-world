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
    destination = Path(args.output).expanduser().resolve()
    if destination.exists():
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


def send(args):
    archive = Path(args.archive).expanduser().resolve()
    sha = release_identity(archive)
    if sha != latest_main():
        raise ValueError("Main advanced since this build. Build the latest committed main before deploying")
    operation = shlex.join([args.command, sha, digest(archive)])
    command = shlex.join(['sudo', '-n', '/usr/local/sbin/exoplanet-world-deploy', operation])
    with archive.open('rb') as incoming:
        run(ssh_args(args.host, args.identity) + [command], stdin=incoming)


@contextmanager
def build_lock(cache):
    cache.mkdir(parents=True, exist_ok=True)
    with (cache/'build.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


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


def native_build(sha, source_archive):
    if not HEX.fullmatch(sha):
        raise ValueError("Invalid source revision")
    node = json.loads(subprocess.check_output(['node', '-p',
                      'JSON.stringify({platform:process.platform,arch:process.arch,major:process.versions.node.split(".")[0]})'], text=True))
    if node.get('platform') != 'linux' or node.get('arch') != 'arm64' or node.get('major') not in {'22','24'}:
        raise ValueError("The native builder requires Linux ARM64 and Node 22 or 24")
    cache = Path.home()/'.cache/exoplanet-world-native-build'
    with build_lock(cache), tempfile.TemporaryDirectory(prefix='release-', dir=cache) as folder:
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
        run(['npm','run','build'], cwd=source, env=env, stdout=sys.stderr)
        run(['node','scripts/package-native-web.mjs',sha], cwd=source, env=env, stdout=sys.stderr)
        release = work/'release'; release.mkdir()
        with tarfile.open(source_archive) as bundle:
            bundle.extractall(release, filter='data')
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
        archive = work/'release.tar.gz'
        with tarfile.open(archive, 'w:gz', dereference=True) as bundle:
            bundle.add(release, arcname='.')
        if release_identity(archive) != sha:
            raise ValueError('Native build revision mismatch')
        with archive.open('rb') as stream:
            shutil.copyfileobj(stream, sys.stdout.buffer)
        # Only old dependency caches owned by this builder; never runtime data.
        others = sorted((path for path in (cache/'dependencies').iterdir() if path != dependencies
                         and re.fullmatch('[a-f0-9]{64}', path.name) and not path.is_symlink()),
                        key=lambda path:path.stat().st_mtime, reverse=True)
        for old in others[1:]:
            shutil.rmtree(old)


def main():
    if len(sys.argv) == 4 and sys.argv[1] == '_build-native':
        native_build(sys.argv[2], Path(sys.argv[3]))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('build','verify','deploy'):
        command = commands.add_parser(name)
        command.add_argument('--host', required=True, help='Operator SSH account with native Node 22/24 and receiver sudo access')
        command.add_argument('--identity', required=True, help='Private operator SSH key; never included in source or release')
        command.add_argument('--output' if name == 'build' else '--archive', required=True)
    args = parser.parse_args()
    build(args) if args.command == 'build' else send(args)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Manual release stopped: {error}', file=sys.stderr)
        sys.exit(1)
