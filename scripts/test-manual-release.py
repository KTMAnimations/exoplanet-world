"""Local release-command checks; no network, services or real keys."""
import argparse
import importlib.util
import io
import json
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('manual_release', Path(__file__).with_name('manual-release.py'))
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ManualReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.key = self.root/'test-key'; self.key.write_text('dummy test fixture')
        self.sha = 'a'*40

    def archive(self, platform='linux', private=False):
        archive = self.root/'release.tar.gz'
        with tarfile.open(archive, 'w:gz') as bundle:
            files = {'package.json':b'{}','package-lock.json':b'{}',
                     'services/worker/requirements.txt':b'', 'services/submission/requirements.txt':b'',
                     '.native/web/server.js':b'// fixture',
                     '.native/web/release.json':json.dumps({'sha':self.sha,'platform':platform,'arch':'arm64'}).encode()}
            if private: files['.env'] = b'private fixture'
            for name, data in files.items():
                entry = tarfile.TarInfo('./'+name); entry.size=len(data)
                bundle.addfile(entry, io.BytesIO(data))
        return archive

    def test_archive_requires_native_build_and_excludes_private_environment(self):
        self.assertEqual(release.release_identity(self.archive()), self.sha)
        with self.assertRaisesRegex(ValueError, 'native Linux ARM64'):
            release.release_identity(self.archive(platform='darwin'))
        with self.assertRaisesRegex(ValueError, 'environment'):
            release.release_identity(self.archive(private=True))

    def test_export_uses_only_committed_files_even_with_local_edits(self):
        repo = self.root/'repo'; repo.mkdir()
        for args in (['git','init','-b','main'], ['git','config','user.name','Fixture'],
                     ['git','config','user.email','fixture@example.invalid']):
            subprocess.run(args, cwd=repo, check=True, capture_output=True)
        (repo/'source.txt').write_text('committed')
        (repo/'.gitattributes').write_bytes((release.ROOT/'.gitattributes').read_bytes())
        report = repo/'docs/reports/discovery-fixture/evidence.json'
        report.parent.mkdir(parents=True)
        report.write_text('{"public_research_fixture":true}')
        for name in ('discovery-fixture-replay.tar.gz', 'discovery-fixture-result.json'):
            (repo/'docs'/name).write_text('Research evidence stays in Git.')
        guide = repo/'docs/automatic-deployment.md'
        guide.write_text('Keep deployment instructions in the release.')
        for name in ('services/worker/tests/test_fixture.py', 'services/submission/tests/test_fixture.py',
                     'scripts/test-fixture.mjs', 'services/worker/app/science.py', 'scripts/build-browser-runner.mjs',
                     'services/worker/tests/fixtures/lco-equipment-inventory.json'):
            file = repo/name; file.parent.mkdir(parents=True, exist_ok=True); file.write_text('fixture')
        subprocess.run(['git','add','source.txt','.gitattributes','docs','services','scripts'], cwd=repo, check=True)
        subprocess.run(['git','commit','-m','fixture'], cwd=repo, check=True, capture_output=True)
        sha = subprocess.check_output(['git','rev-parse','HEAD'], cwd=repo, text=True).strip()
        (repo/'source.txt').write_text('unfinished local edits')
        (repo/'.env').write_text('private fixture')
        output = self.root/'source.tar'
        release.export_source(repo, sha, output)
        with tarfile.open(output) as bundle:
            self.assertEqual(bundle.extractfile('source.txt').read(), b'committed')
            self.assertNotIn('.env', bundle.getnames())
            self.assertNotIn('docs/reports/discovery-fixture/evidence.json', bundle.getnames())
            self.assertNotIn('docs/discovery-fixture-replay.tar.gz', bundle.getnames())
            self.assertNotIn('docs/discovery-fixture-result.json', bundle.getnames())
            self.assertNotIn('docs/automatic-deployment.md', bundle.getnames())
            self.assertNotIn('services/worker/tests/test_fixture.py', bundle.getnames())
            self.assertNotIn('services/submission/tests/test_fixture.py', bundle.getnames())
            self.assertNotIn('scripts/test-fixture.mjs', bundle.getnames())
            self.assertIn('services/worker/app/science.py', bundle.getnames())
            self.assertIn('scripts/build-browser-runner.mjs', bundle.getnames())
            self.assertIn('services/worker/tests/fixtures/lco-equipment-inventory.json', bundle.getnames())
        self.assertEqual(subprocess.check_output(['git','show',sha+':docs/reports/discovery-fixture/evidence.json'], cwd=repo),
                         b'{"public_research_fixture":true}')

    def test_public_assets_ship_once_and_only_after_exact_verification(self):
        root = self.root/'release'; frontend = root/'.native/web'
        source = root/'public/asteroids/guide.gif'
        target = frontend/'public/asteroids/guide.gif'
        source.parent.mkdir(parents=True); source.write_bytes(b'original-public-pixels')
        with self.assertRaisesRegex(ValueError, 'missing or changed'):
            release.omit_duplicate_public_assets(root, frontend)
        self.assertTrue(source.exists())
        target.parent.mkdir(parents=True); target.write_bytes(b'different')
        with self.assertRaisesRegex(ValueError, 'missing or changed'):
            release.omit_duplicate_public_assets(root, frontend)
        self.assertTrue(source.exists())
        target.write_bytes(source.read_bytes())
        release.omit_duplicate_public_assets(root, frontend)
        self.assertFalse((root/'public').exists())
        self.assertEqual(target.read_bytes(), b'original-public-pixels')

    def test_stale_main_never_reaches_ssh(self):
        args = argparse.Namespace(archive=str(self.archive()), command='deploy', host='ubuntu@host', identity=str(self.key))
        with patch.object(release, 'latest_main', return_value='b'*40), patch.object(release, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'Main advanced'):
                release.send(args)
        run.assert_not_called()

    def test_verify_uses_the_existing_receiver_with_host_checks_and_exact_archive(self):
        args = argparse.Namespace(archive=str(self.archive()), command='verify', host='ubuntu@host', identity=str(self.key))
        with patch.object(release, 'latest_main', return_value=self.sha), patch.object(release, 'run') as run:
            release.send(args)
        command = run.call_args.args[0]
        self.assertIn('StrictHostKeyChecking=yes', command)
        remote = shlex.split(command[-1])
        self.assertEqual(remote[:3], ['sudo','-n','/usr/local/sbin/exoplanet-world-deploy'])
        self.assertEqual(remote[3], f'verify {self.sha} {release.digest(Path(args.archive))}')

    def test_ssh_rejects_option_injection(self):
        with self.assertRaisesRegex(ValueError, 'valid SSH host'):
            release.ssh_args('-oProxyCommand=anything', self.key)

    def test_low_space_stops_build_without_removing_data(self):
        with patch.object(release.shutil, 'disk_usage') as usage, patch.object(release.shutil, 'rmtree') as remove:
            usage.return_value.free = 2 * 1024**3
            with self.assertRaisesRegex(ValueError, 'at least 3 GiB free'):
                release.require_build_space(self.root)
            remove.assert_not_called()

    def test_native_build_reuses_dependencies_and_packages_fresh_committed_source(self):
        original = self.root/'source'; original.mkdir()
        files = {'package.json':'{}','package-lock.json':'{}',
                 'services/worker/requirements.txt':'','services/submission/requirements.txt':'',
                 'services/browser_runner/wheels/fixture.whl':'compiled browser build input',
                 'services/browser_runner/wheels/manifest.json':'{}'}
        for name, data in files.items():
            file = original/name;file.parent.mkdir(parents=True,exist_ok=True);file.write_text(data)
        source_archive = self.root/'source.tar'
        with tarfile.open(source_archive,'w') as bundle: bundle.add(original,arcname='.')
        installs, commands = [], []
        def simulate(command, cwd, **_options):
            commands.append(command)
            if command[:2] == ['npm','ci']:
                installs.append(cwd)
                modules=cwd/'node_modules';modules.mkdir();(modules/'fixture.js').write_text('fixture')
            elif command[:3] == ['npm','run','build']:
                self.assertTrue((cwd/'services/browser_runner/wheels/fixture.whl').is_file())
                (cwd/'.env').write_text('must not enter release')
            elif command[:2] == ['node','scripts/package-native-web.mjs']:
                self.assertEqual((cwd/'node_modules/fixture.js').stat().st_ino,
                                 (installs[0]/'node_modules/fixture.js').stat().st_ino)
                with tarfile.open(cwd/'native-web.tar.gz','w:gz') as bundle:
                    for name, data in {'server.js':b'fixture','public/browser/python.zip':b'compiled science bundle',
                                      'services/browser_runner/wheels/fixture.whl':b'duplicate traced build input',
                                      'services/browser_runner/wheels/manifest.json':b'{}',
                                      'release.json':json.dumps({'sha':self.sha,'platform':'linux','arch':'arm64'}).encode()}.items():
                        entry=tarfile.TarInfo(name);entry.size=len(data);bundle.addfile(entry,io.BytesIO(data))
        class Output:
            def __init__(self): self.buffer=io.BytesIO()
        with patch.object(release.Path,'home',return_value=self.root/'operator'), \
             patch.object(release.subprocess,'check_output',return_value='{"platform":"linux","arch":"arm64","major":"24"}'), \
             patch.object(release,'run',side_effect=simulate):
            for _ in range(2):
                output=Output()
                with patch.object(release.sys,'stdout',output): release.native_build(self.sha,source_archive)
                with tarfile.open(fileobj=io.BytesIO(output.buffer.getvalue()),mode='r:gz') as bundle:
                    self.assertNotIn('./.env',bundle.getnames())
                    self.assertIn('./.native/web/server.js',bundle.getnames())
                    self.assertNotIn('./services/browser_runner/wheels/fixture.whl',bundle.getnames())
                    self.assertIn('./services/browser_runner/wheels/manifest.json',bundle.getnames())
                    self.assertNotIn('./.native/web/services/browser_runner/wheels/fixture.whl',bundle.getnames())
                    self.assertIn('./.native/web/services/browser_runner/wheels/manifest.json',bundle.getnames())
                    self.assertEqual(bundle.extractfile('./.native/web/public/browser/python.zip').read(), b'compiled science bundle')
        self.assertEqual(len(installs),1)
        audit = next(i for i, command in enumerate(commands) if command[1:] == ['scripts/audit-lco-instruments.py', '--offline'])
        install = next(i for i, command in enumerate(commands) if command[:2] == ['npm', 'ci'])
        self.assertLess(audit, install)


if __name__ == '__main__':
    unittest.main()
