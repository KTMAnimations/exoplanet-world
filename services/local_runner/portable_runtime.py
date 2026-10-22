"""Install the website's verified fitting assets and a private Node when needed."""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import urllib.request
import zipfile


def download(address, *, maximum=150 * 1024**2):
    request = urllib.request.Request(address, headers={"User-Agent": "Exoplanet-World-Desktop/1.0"})
    with urllib.request.urlopen(request, timeout=90) as response:
        data = response.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("Scientific runtime download exceeded its expected size.")
    return data


def node_executable(cache):
    if installed := shutil.which("node"):
        result = subprocess.run([installed, "--version"], capture_output=True, text=True)
        if result.returncode == 0 and result.stdout.strip().split('.')[0] in {'v22', 'v24'}:
            return installed
    lock = json.loads(Path(__file__).with_name('node-runtime.json').read_text())
    system = {'Darwin': 'darwin', 'Linux': 'linux', 'Windows': 'win'}.get(platform.system())
    arch = {'arm64': 'arm64', 'aarch64': 'arm64', 'x86_64': 'x64', 'AMD64': 'x64'}.get(platform.machine())
    extension = 'zip' if system == 'win' else 'tar.xz' if system == 'linux' else 'tar.gz'
    name = f"node-{lock['version']}-{system}-{arch}.{extension}"
    if name not in lock['files']:
        raise ValueError('No shared fitting runtime is available for this operating system and CPU.')
    directory = cache / ('node-' + lock['version'])
    executable = directory / ('node.exe' if system == 'win' else 'node')
    if not executable.is_file():
        print('Installing the private scientific fitting runtime…', flush=True)
        data = download(f"https://nodejs.org/dist/{lock['version']}/{name}")
        if hashlib.sha256(data).hexdigest() != lock['files'][name]:
            raise ValueError('Scientific runtime executable checksum mismatch.')
        prefix = f"node-{lock['version']}-{system}-{arch}"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if system == 'win':
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                binary, license_text = archive.read(prefix + '/node.exe'), archive.read(prefix + '/LICENSE')
        else:
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                binary = archive.extractfile(prefix + '/bin/node').read()
                license_text = archive.extractfile(prefix + '/LICENSE').read()
        temporary = executable.with_suffix('.partial')
        temporary.write_bytes(binary)
        temporary.chmod(0o700)
        temporary.replace(executable)
        (directory / 'LICENSE').write_bytes(license_text)
    return str(executable)


def ensure_runtime(server, cache):
    from app.local_results import worker_digest
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    expected = worker_digest()
    runtime = cache / expected
    complete = runtime / '.verified'
    if not complete.is_file():
        print('Downloading the shared EXOTIC fitting libraries…', flush=True)
        manifest_data = download(server.rstrip('/') + '/browser/runtime.json', maximum=1024**2)
        manifest = json.loads(manifest_data)
        if (manifest.get('workerSha256') != expected or manifest.get('sampler') != 'ultranest 3.6.5'
                or manifest.get('pyodide') != '0.26.4'):
            raise ValueError('Update the local helper to match the current scientific runtime.')
        runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
        source = download(server.rstrip('/') + '/browser/python.zip?sha256=' + manifest['pythonSha256'])
        if hashlib.sha256(source).hexdigest() != manifest['pythonSha256']:
            raise ValueError('Scientific Python source checksum mismatch.')
        (runtime / 'python.zip').write_bytes(source)
        assets = runtime / 'pyodide/0.26.4'
        assets.mkdir(parents=True, exist_ok=True)
        for name, checksum in manifest['runtimeFiles'].items():
            if Path(name).name != name or '/' in name or '\\' in name or name in {'.', '..'}:
                raise ValueError('Invalid scientific asset name.')
            destination = assets / (name + '.gz')
            data = destination.read_bytes() if destination.is_file() else None
            if data is None or hashlib.sha256(gzip.decompress(data)).hexdigest() != checksum:
                data = download(server.rstrip('/') + '/browser/pyodide/0.26.4/' + name + '.gz')
                if hashlib.sha256(gzip.decompress(data)).hexdigest() != checksum:
                    raise ValueError('Scientific library checksum mismatch.')
                destination.write_bytes(data)
        (runtime / 'runtime.json').write_bytes(manifest_data)
        complete.write_text(expected)
    os.environ['EXOPLANET_WORLD_FIT_RUNTIME'] = str(runtime)
    os.environ['EXOPLANET_WORLD_NODE_EXECUTABLE'] = node_executable(cache)
