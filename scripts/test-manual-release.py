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
        source = root/'public/gallery/guide.gif'
        target = frontend/'public/gallery/guide.gif'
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

    def test_shared_scientific_profile_changes_the_submission_service_signature(self):
        source = self.root/'services/worker/app/liverpool_metadata.py'
        source.parent.mkdir(parents=True)
        (self.root/'services/submission').mkdir(parents=True)
        source.write_text('verified original profile')
        for name in ('eso_metadata.py', 'noirlab_metadata.py'):
            (source.parent/name).write_text('verified raw archive profile')
        release.record_shared_service_inputs(self.root)
        signature = release.receiver_module().service_signature
        first = signature(self.root, 'submission')
        release.record_shared_service_inputs(self.root)
        self.assertEqual(first, signature(self.root, 'submission'))
        source.write_text('updated verified profile')
        release.record_shared_service_inputs(self.root)
        self.assertNotEqual(first, signature(self.root, 'submission'))
        saved = json.loads((self.root/'services/submission/shared-inputs.json').read_text())
        self.assertEqual(saved['services/worker/app/liverpool_metadata.py'], release.digest(source))

    def test_browser_packaging_keeps_exact_loaded_assets_and_stable_worker(self):
        browser = self.root/'public/browser'; browser.mkdir(parents=True)
        hashed = {'js': 'workspace-' + 'a'*16 + '.js', 'css': 'workspace-' + 'b'*16 + '.css'}
        for extension, name in hashed.items():
            data = ('unchanged ' + extension).encode()
            (browser/('workspace.' + extension)).write_bytes(data)
            (browser/name).write_bytes(data)
        (browser/'worker.js').write_text('stable worker remains available')
        html = f'<link href="/browser/{hashed["css"]}"><script src="/browser/{hashed["js"]}"></script>'
        (browser/'index.html').write_text(html)
        (browser/hashed['css']).write_text('mismatched output')
        with self.assertRaisesRegex(ValueError, 'identical hashed'):
            release.omit_browser_build_intermediates(self.root)
        self.assertTrue((browser/'workspace.js').exists())
        self.assertTrue((browser/'workspace.css').exists())
        (browser/hashed['css']).write_bytes((browser/'workspace.css').read_bytes())
        release.omit_browser_build_intermediates(self.root)
        self.assertFalse((browser/'workspace.js').exists())
        self.assertFalse((browser/'workspace.css').exists())
        for extension, name in hashed.items():
            self.assertEqual((browser/name).read_bytes(), ('unchanged ' + extension).encode())
        self.assertEqual((browser/'index.html').read_text(), html)
        self.assertTrue((browser/'worker.js').is_file())

    def test_main_advancing_before_build_never_exports_or_overwrites_archive(self):
        archive = self.archive()
        original = archive.read_bytes()
        args = argparse.Namespace(output=str(archive), expected_sha=self.sha)
        with patch.object(release, 'latest_main', return_value='b'*40), patch.object(release, 'export_source') as export:
            with self.assertRaises(release.MainAdvanced): release.build(args)
        export.assert_not_called()
        self.assertEqual(archive.read_bytes(), original)

    def test_verify_uses_the_existing_receiver_with_host_checks_and_exact_archive(self):
        args = argparse.Namespace(archive=str(self.archive()), command='verify', host='ubuntu@host', identity=str(self.key))
        with patch.object(release, 'latest_main', return_value=self.sha), patch.object(release, 'run') as run:
            release.send(args)
        command = run.call_args.args[0]
        self.assertIn('StrictHostKeyChecking=yes', command)
        remote = shlex.split(command[-1])
        self.assertEqual(remote[:2], ['python3','-c'])
        self.assertIn('/usr/local/sbin/exoplanet-world-deploy', remote[2])
        self.assertEqual(remote[-3:], [self.sha, release.digest(Path(args.archive)), 'verify'])

    def test_ssh_rejects_option_injection(self):
        with self.assertRaisesRegex(ValueError, 'valid SSH host'):
            release.ssh_args('-oProxyCommand=anything', self.key)

    def test_missing_remote_archive_falls_back_to_exact_local_bytes(self):
        archive = self.archive()
        args = argparse.Namespace(archive=str(archive), command='verify', host='ubuntu@host', identity=str(self.key))
        sent = []
        def simulate(command, **options):
            if not sent:
                sent.append('remote')
                raise subprocess.CalledProcessError(44, command)
            sent.append(options['stdin'].read())
        with patch.object(release, 'latest_main', return_value=self.sha), patch.object(release, 'run', side_effect=simulate):
            release.send(args)
        self.assertEqual(sent, ['remote', archive.read_bytes()])

    def test_receiver_failure_does_not_trigger_a_second_deployment(self):
        args = argparse.Namespace(archive=str(self.archive()), command='deploy', host='ubuntu@host', identity=str(self.key))
        with patch.object(release, 'latest_main', return_value=self.sha), \
             patch.object(release, 'run', side_effect=subprocess.CalledProcessError(1, 'receiver')) as command:
            with self.assertRaises(subprocess.CalledProcessError): release.send(args)
        self.assertEqual(command.call_count, 1)

    def test_stage_cache_detects_corruption_and_input_changes(self):
        source = self.root/'source'; source.mkdir()
        (source/'science.py').write_text('version one')
        key = release.inputs_digest(source, ['science.py'], 'dependencies')
        calls = []
        def build():
            calls.append(True)
            (source/'bundle').write_bytes(b'verified science')
        cache = self.root/'science-cache'
        release.cached_stage(source, cache, key, ['bundle'], build)
        (source/'bundle').unlink()
        release.cached_stage(source, cache, key, ['bundle'], build)
        self.assertEqual(len(calls), 1)
        self.assertEqual((source/'bundle').read_bytes(), b'verified science')
        (cache/key/'bundle').write_bytes(b'corrupt cache')
        release.cached_stage(source, cache, key, ['bundle'], build)
        self.assertEqual(len(calls), 2)
        (source/'unrelated.tsx').write_text('UI only')
        self.assertEqual(key, release.inputs_digest(source, ['science.py'], 'dependencies'))
        (source/'science.py').write_text('version two')
        self.assertNotEqual(key, release.inputs_digest(source, ['science.py'], 'dependencies'))
        self.assertNotEqual(key, release.inputs_digest(source, ['science.py'], 'new dependencies'))

    def test_coordinator_rebuilds_advanced_main_then_coalesces_the_next_request(self):
        args = argparse.Namespace(host='ubuntu@host', identity=str(self.key), command='release')
        newer = 'b'*40
        builds, operations = [], []
        def build(argument):
            builds.append(argument.output)
            return self.sha if len(builds) == 1 else newer
        def send(argument):
            operations.append(argument.command)
            if len(operations) == 1: raise release.MainAdvanced('new commit')
        with patch.object(release.Path, 'home', return_value=self.root), \
             patch.object(release, 'latest_main', side_effect=[self.sha, newer, newer]), \
             patch.object(release, 'build', side_effect=build), \
             patch.object(release, 'send', side_effect=send), \
             patch.object(release, 'deployed_and_healthy', return_value=True):
            release.coordinated_release(args)
            release.coordinated_release(args)
        self.assertEqual(len(builds), 2)
        self.assertEqual(operations, ['verify', 'verify', 'deploy'])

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
                 'services/worker/app/liverpool_metadata.py':'verified shared profile',
                 'services/worker/app/eso_metadata.py':'verified shared profile',
                 'services/worker/app/noirlab_metadata.py':'verified shared profile',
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
            elif command == ['node','scripts/build-browser-runner.mjs','--science-only']:
                target=cwd/'public/browser/runtime.json';target.parent.mkdir(parents=True);target.write_text('{}')
            elif command == ['node','node_modules/next/dist/bin/next','build']:
                target=cwd/'.next/cache/warm'
                if commands.count(['node','node_modules/next/dist/bin/next','build']) > 1:
                    self.assertEqual(target.read_text(), 'warm')
                target.parent.mkdir(parents=True,exist_ok=True);target.write_text('warm')
                self.assertTrue((cwd/'services/browser_runner/wheels/fixture.whl').is_file())
                (cwd/'.env').write_text('must not enter release')
            elif command[:2] == ['node','scripts/package-native-web.mjs']:
                self.assertEqual((cwd/'node_modules/fixture.js').stat().st_ino,
                                 (installs[0]/'node_modules/fixture.js').stat().st_ino)
                with tarfile.open(cwd/'native-web.tar.gz','w:gz') as bundle:
                    for name, data in {'server.js':b'fixture','public/browser/python.zip':b'compiled science bundle',
                                      'services/browser_runner/wheels/fixture.whl':b'duplicate traced build input',
                                      'services/browser_runner/wheels/manifest.json':b'{}',
                                      'release.json':json.dumps({'sha':command[-1],'platform':'linux','arch':'arm64'}).encode()}.items():
                        entry=tarfile.TarInfo(name);entry.size=len(data);bundle.addfile(entry,io.BytesIO(data))
        class Output:
            def __init__(self): self.buffer=io.BytesIO()
        with patch.object(release.Path,'home',return_value=self.root/'operator'), \
             patch.object(release.subprocess,'check_output',return_value='{"platform":"linux","arch":"arm64","major":"24"}'), \
             patch.object(release,'run',side_effect=simulate):
            for sha in [self.sha,self.sha,'b'*40]:
                output=Output()
                with patch.object(release.sys,'stdout',output): release.native_build(sha,source_archive)
                with tarfile.open(fileobj=io.BytesIO(output.buffer.getvalue()),mode='r:gz') as bundle:
                    self.assertNotIn('./.env',bundle.getnames())
                    self.assertIn('./.native/web/server.js',bundle.getnames())
                    self.assertNotIn('./services/browser_runner/wheels/fixture.whl',bundle.getnames())
                    self.assertIn('./services/browser_runner/wheels/manifest.json',bundle.getnames())
                    self.assertNotIn('./.native/web/services/browser_runner/wheels/fixture.whl',bundle.getnames())
                    self.assertIn('./.native/web/services/browser_runner/wheels/manifest.json',bundle.getnames())
                    self.assertEqual(bundle.extractfile('./.native/web/public/browser/python.zip').read(), b'compiled science bundle')
        self.assertEqual(len(installs),1)
        self.assertEqual(commands.count(['node','scripts/build-browser-runner.mjs','--science-only']),1)
        # The outdated local helper is no longer built or offered for download.
        self.assertNotIn(['node','scripts/build-local-runner.mjs'],commands)
        self.assertEqual(commands.count(['node','node_modules/next/dist/bin/next','build']),2)
        audit = next(i for i, command in enumerate(commands) if command[1:] == ['scripts/audit-lco-instruments.py', '--offline'])
        install = next(i for i, command in enumerate(commands) if command[:2] == ['npm', 'ci'])
        self.assertLess(audit, install)


if __name__ == '__main__':
    unittest.main()
