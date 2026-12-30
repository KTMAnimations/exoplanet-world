"""installs shared runtime without double packaging"""
import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from unittest.mock import patch

import pytest

spec = importlib.util.spec_from_file_location('portable_runtime', Path(__file__).parents[2] / 'local_runner/portable_runtime.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def assets(worker='a'*64):
    source, library = b'python source archive', b'compiled scientific library'
    manifest = {'workerSha256': worker, 'sampler': 'ultranest 3.6.5', 'pyodide': '0.26.4',
                'pythonSha256': hashlib.sha256(source).hexdigest(),
                'runtimeFiles': {'pyodide.js': hashlib.sha256(library).hexdigest()}}
    def download(address, **_):
        if '/runtime.json' in address: return json.dumps(manifest).encode()
        if '/python.zip' in address: return source
        return gzip.compress(library)
    return manifest, download


def test_standalone_exotic_child_validates_the_same_worker_digest(tmp_path):
    from app.local_results import worker_digest
    directory = Path(__file__).resolve().parents[1] / "app"
    (tmp_path / "runtime.json").write_text(json.dumps({"workerSha256": worker_digest()}))
    (tmp_path / "python.zip").touch()
    env = dict(os.environ, EXOPLANET_WORLD_FIT_RUNTIME=str(tmp_path), EXOPLANET_WORLD_WORK_ROOT=str(tmp_path),
               EXOPLANET_WORLD_NODE_EXECUTABLE=sys.executable)
    env.pop("PYTHONPATH", None)
    child = "from exotic_reduction import command; import sys; command({'operation':'reduce'}, sys.argv[1])"
    subprocess.run([sys.executable, "-B", "-c", child, str(tmp_path)], cwd=directory, env=env, check=True)
    assert json.loads((tmp_path / "request.json").read_text()) == {"operation": "reduce"}


def test_installs_matching_assets_once_and_sets_private_runtime():
    _, download = assets()
    with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ), \
         patch('app.local_results.worker_digest', return_value='a'*64), \
         patch.object(installer, 'download', side_effect=download) as network, \
         patch.object(installer, 'node_executable', return_value='/private/node'):
        installer.ensure_runtime('https://example.test', Path(folder))
        manifest = Path(os.environ['EXOPLANET_WORLD_FIT_RUNTIME'])/'runtime.json'
        assert manifest.is_file()
        assert os.environ['EXOPLANET_WORLD_NODE_EXECUTABLE'] == '/private/node'
        assert network.call_count == 3
        installer.ensure_runtime('https://example.test', Path(folder))
        assert network.call_count == 3


def test_rejects_mismatched_worker_and_corrupt_science_downloads():
    manifest, download = assets()
    with tempfile.TemporaryDirectory() as folder, patch('app.local_results.worker_digest', return_value='b'*64), \
         patch.object(installer, 'download', side_effect=download):
        with pytest.raises(ValueError, match='Update the local helper'):
            installer.ensure_runtime('https://example.test', Path(folder))
    def corrupt(address, **options):
        return b'wrong source' if '/python.zip' in address else download(address, **options)
    with tempfile.TemporaryDirectory() as folder, patch('app.local_results.worker_digest', return_value='a'*64), \
         patch.object(installer, 'download', side_effect=corrupt):
        with pytest.raises(ValueError, match='checksum mismatch'):
            installer.ensure_runtime('https://example.test', Path(folder))
        assert not list(Path(folder).rglob('.verified'))


def test_installs_only_the_verified_platform_executable_without_extracting_other_members():
    lock = json.loads(Path(installer.__file__).with_name('node-runtime.json').read_text())
    name = f"node-{lock['version']}-linux-arm64.tar.xz"
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w:xz') as tar:
        for member, content in [(f"node-{lock['version']}-linux-arm64/bin/node", b'private executable'),
                                (f"node-{lock['version']}-linux-arm64/LICENSE", b'license'),
                                ('../../outside', b'must not be extracted')]:
            item = tarfile.TarInfo(member); item.size = len(content); tar.addfile(item, io.BytesIO(content))
    data = archive.getvalue()
    with tempfile.TemporaryDirectory() as folder, patch.object(installer.shutil, 'which', return_value=None), \
         patch.object(installer.platform, 'system', return_value='Linux'), \
         patch.object(installer.platform, 'machine', return_value='aarch64'), \
         patch.object(installer, 'download', return_value=data):
        with pytest.raises(ValueError, match='checksum mismatch'):
            installer.node_executable(Path(folder))
        with patch.dict(lock['files'], {name: hashlib.sha256(data).hexdigest()}), \
             patch.object(installer.json, 'loads', return_value=lock):
            executable = Path(installer.node_executable(Path(folder)))
            assert executable.read_bytes() == b'private executable'
            assert sorted(path.name for path in executable.parent.iterdir()) == ['LICENSE', 'node']


def test_download_identifies_the_desktop_application_to_the_asset_server():
    from unittest.mock import MagicMock
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b'verified bytes'
    with patch.object(installer.urllib.request, 'urlopen', return_value=response) as request:
        assert installer.download('https://example.test/runtime.json') == b'verified bytes'
    assert request.call_args.args[0].get_header('User-agent') == 'Exoplanet-World-Desktop/1.0'
    assert request.call_args.kwargs['timeout'] == 90
