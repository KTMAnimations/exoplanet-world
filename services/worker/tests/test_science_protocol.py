import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from astropy.io import fits

from app.science_protocol import calibration_runtime, configure, seeded_registration
from app.exotic_reduction import command


def test_native_launcher_delegates_without_importing_unused_scientific_libraries(tmp_path):
    import subprocess
    import sys
    script = Path(__file__).parents[1] / 'app/exotic_process.py'
    package = tmp_path / 'app'
    package.mkdir()
    (package / '__init__.py').touch()
    (package / script.name).write_bytes(script.read_bytes())
    (package / 'exotic_reduction.py').write_text(
        "import sys\ndef reduce():\n"
        "    assert __package__ == 'app'\n"
        "    assert not {'pandas', 'scipy', 'astropy', 'exotic'}.intersection(sys.modules)\n"
        "    assert sys.argv[1:] == ['-red', 'inits.json', '-ov']\n"
        "    return 7\n")
    result = subprocess.run([sys.executable, str(package / script.name), '-red', 'inits.json', '-ov'],
                            capture_output=True, text=True)
    assert result.returncode == 7, result.stderr


def test_real_launcher_loads_manifest_and_calls_node_from_observation(tmp_path):
    import os
    import subprocess
    import sys
    from app.local_results import worker_digest
    script = Path(__file__).parents[1] / 'app/exotic_process.py'
    (tmp_path / 'runtime.json').write_text(json.dumps({'workerSha256': worker_digest()}))
    (tmp_path / 'python.zip').touch()
    node = tmp_path / 'node'
    node.write_text(f'#!{sys.executable}\nimport json,sys\nfrom pathlib import Path\n'
                    'assert Path(sys.argv[1]).name == "exotic_reduction.mjs"\n'
                    'request = json.loads(Path(sys.argv[4]).read_text())\n'
                    'assert request == dict(operation="reduce", root=str(Path.cwd()), argv=["-red","inits.json","-ov"])\n')
    node.chmod(0o700)
    env = dict(os.environ, EXOPLANET_WORLD_NODE_EXECUTABLE=str(node), EXOPLANET_WORLD_FIT_RUNTIME=str(tmp_path),
               EXOPLANET_WORLD_JOB_ROOT=str(tmp_path), EXOPLANET_WORLD_WORK_ROOT=str(tmp_path))
    result = subprocess.run([sys.executable, '-I', str(script), '-red', 'inits.json', '-ov'], cwd=tmp_path,
                            env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_reductions_use_astroalign_unchanged():
    import astroalign
    original = astroalign._ransac
    configure()
    assert astroalign._ransac is original, "Registration randomness is upstream Astroalign's"


def test_a_comparison_seed_repeats_registration_and_recovers_known_geometry():
    import astroalign
    from skimage.transform import SimilarityTransform
    rng = np.random.default_rng(19)
    source = rng.uniform(10, 600, (45, 2))
    expected = SimilarityTransform(scale=1.02, rotation=.08, translation=(12, -7))
    destination = np.concatenate([expected(source) + rng.normal(0, .03, source.shape), rng.uniform(0, 650, (6, 2))])
    original = astroalign._ransac
    try:
        assert seeded_registration(20261021) is original
        first, matches = astroalign.find_transform(source, destination)
        np.random.default_rng().uniform(size=1000)
        np.random.seed(932)
        assert seeded_registration(20261021) is original, "Seeding again wraps the original only once"
        second, _ = astroalign.find_transform(source, destination)
        np.testing.assert_array_equal(first.params, second.params)
        assert np.max(np.linalg.norm(first(source) - expected(source), axis=1)) < .1
        assert len(matches[0]) >= 35
    finally:
        astroalign._ransac = original


def test_comparison_controls_python_without_resetting_numpy(monkeypatch):
    import astroalign
    import random
    from app import science_protocol
    monkeypatch.setattr(astroalign, "_ransac", astroalign._ransac)
    monkeypatch.setattr(science_protocol, "_comparison_seed", None)
    previous = random.getstate()
    before = np.random.get_state()
    try:
        science_protocol.configure_comparison()
        first = random.random()
        random.random()
        science_protocol.configure_comparison()
        assert first == random.random()
        assert science_protocol._comparison_seed == 20261021
        after = np.random.get_state()
        np.testing.assert_array_equal(before[1], after[1])
        assert before[0] == after[0] and before[2:] == after[2:]
    finally:
        random.setstate(previous)


def test_native_and_wasm_calibration_caches_cannot_collide():
    native = calibration_runtime()
    with patch("app.science_protocol.sys.platform", "emscripten"):
        portable = calibration_runtime()
    assert native != portable
    assert {key: value for key, value in native.items() if key != 'platform'} == {
        key: value for key, value in portable.items() if key != 'platform'}


def test_frame_checks_read_the_installed_library_versions_once():
    from app import science_protocol
    science_protocol._library_versions.cache_clear()
    try:
        with patch("app.science_protocol.version", wraps=science_protocol.version) as lookup:
            first = calibration_runtime()
            assert [calibration_runtime() for _ in range(3)] == [first] * 3
        assert sorted(call.args[0] for call in lookup.call_args_list) == ["astropy", "ccdproc", "numpy"]
        assert list(first) == ["platform", "numpy", "astropy", "ccdproc"]
        #each caller stores its own copy
        first["numpy"] = "changed"
        assert calibration_runtime()["numpy"] != "changed"
    finally:
        science_protocol._library_versions.cache_clear()


def test_native_host_rejects_a_stale_science_bundle_before_starting_a_calculation(tmp_path):
    (tmp_path/'runtime.json').write_text(json.dumps({'workerSha256': 'old'}))
    with patch('app.exotic_portable.runtime_directory', return_value=tmp_path), patch('app.exotic_reduction.shutil.which', return_value='/node'):
        with pytest.raises(RuntimeError, match='does not match'):
            command({'operation': 'reduce'}, tmp_path)
    assert not (tmp_path/'request.json').exists()


def test_browser_scale_uses_the_same_fits_value_as_server_even_with_a_saved_solve(tmp_path):
    spec = importlib.util.spec_from_file_location('test_browser_engine', Path(__file__).parents[2]/'browser_runner/engine.py')
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    dataset = tmp_path/'dataset'
    dataset.mkdir()
    fits.writeto(dataset/'frame.fits', np.ones((20, 20)), fits.Header({'PIXSCALE': 5.0}))
    (tmp_path/'observation-review.json').write_text(json.dumps({'frames': [{'path': 'frame.fits', 'error': None}]}))
    (tmp_path/'browser-wcs-saved.json').write_text(json.dumps({'reference_file': 'frame.fits', 'state': 'succeeded'}))
    #old browser solve keeps known fits value
    with patch('app.execution_workspace.checked_wcs', return_value=fits.Header({'PIXSCALE': 5.1586})) as solved:
        assert engine.image_scale(tmp_path, 'frame.fits') == 5.0
        solved.assert_not_called()


def test_preparation_failure_keeps_diagnostics_for_the_next_attempt(tmp_path, monkeypatch):
    from app.exotic_reduction import prepare
    from app.models import ReductionRequest
    from app.runner import archive_reduction_log
    monkeypatch.setenv('EXOPLANET_WORLD_WORK_ROOT', str(tmp_path / 'work'))
    monkeypatch.setenv('EXOPLANET_WORLD_DATA_ROOT', str(tmp_path / 'data'))
    request = ReductionRequest(job_id='failed-setup', archive_path='failed-setup/input.zip')
    def start(_args, **kwargs):
        kwargs['stdout'].write('Traceback: setup fixture\nSCIENCE_ERROR: fixture input unavailable\n')
        kwargs['stdout'].flush()
        return object()
    with patch('app.exotic_reduction.command', return_value=(['fixture'], tmp_path / 'result.json')), \
         patch('app.exotic_reduction.subprocess.Popen', side_effect=start), \
         patch('app.runner.wait_for_process', return_value=1):
        with pytest.raises(RuntimeError, match='fixture input unavailable'):
            prepare(request)
    root = tmp_path / 'work' / request.job_id
    diagnostic = (root / 'science-preparation.log').read_text()
    assert 'Traceback: setup fixture' in diagnostic
    archive_reduction_log(root)
    archived = list(root.glob('previous-attempts/*/science-preparation.log'))
    assert len(archived) == 1 and archived[0].read_text() == diagnostic
