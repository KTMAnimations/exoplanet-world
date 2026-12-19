"""Native deployment safety tests; no live services or data are touched."""
import hashlib
import importlib.util
import io
import json
import os
import sqlite3
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('deploy_release', Path(__file__).with_name('deploy-release.py'))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class DeploymentTests(unittest.TestCase):
    def archive(self, root, extra=None):
        file = root / 'source.tar.gz'
        with tarfile.open(file, 'w:gz') as bundle:
            required = ['package.json', 'package-lock.json', 'services/worker/requirements.txt',
                        'services/submission/requirements.txt', '.native/web/server.js',
                        '.native/web/release.json', '.env.example']
            for name in [*required, *(extra or [])]:
                member = tarfile.TarInfo(name)
                member.size = 2
                bundle.addfile(member, io.BytesIO(b'{}'))
        return file

    def test_valid_commit_and_checksum_only(self):
        self.assertEqual(deploy.parse_command(f'deploy {"a" * 40} {"b" * 64}')[0], 'deploy')
        for command in ['bash', 'probe extra', 'deploy main any', f'deploy {"a"*40} {"b"*64}; id', 'verify ../x x']:
            with self.assertRaises(ValueError):
                deploy.parse_command(command)

    def test_native_artifact_accepts_example_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            deploy.validate_archive(self.archive(Path(directory)))

    def test_private_runtime_and_unsafe_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ['.env', '.env.production', 'nested/.env.local', './runtime/work/data', '.git/config', '../oops', '/etc/passwd']:
                with self.assertRaises(ValueError):
                    deploy.validate_archive(self.archive(Path(directory), [name]))

    def test_symlinks_and_special_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'source.tar.gz'
            for kind in [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE]:
                with tarfile.open(file, 'w:gz') as bundle:
                    member = tarfile.TarInfo('linked')
                    member.type, member.linkname = kind, '/etc/passwd'
                    bundle.addfile(member)
                with self.assertRaises(ValueError):
                    deploy.validate_archive(file)

    def test_idle_check_does_not_restart_active_jobs(self):
        with patch.object(deploy, 'active_jobs', side_effect=[1, 0]), patch.object(deploy.time, 'sleep') as sleep:
            deploy.wait_until_idle()
            sleep.assert_called_once_with(20)

    def test_a_wait_asks_for_no_new_work_before_each_check_and_only_for_services_that_take_work(self):
        with tempfile.TemporaryDirectory() as directory:
            flag = Path(directory)/'.draining'
            seen = []
            def jobs(_):
                seen.append(int(flag.read_text()) if flag.exists() else None)
                return 2 - len(seen)
            with patch.object(deploy, 'DRAIN', flag), patch.object(deploy, 'active_jobs', side_effect=jobs), \
                 patch.object(deploy.time, 'sleep'), patch.object(deploy.time, 'time', side_effect=[1000, 1020]):
                deploy.wait_until_idle(['worker'])
            self.assertEqual(seen, [1120, 1140], 'The request is in place before work is counted and renewed while waiting')
            self.assertEqual(flag.stat().st_mode & 0o777, 0o644)
            with patch.object(deploy, 'DRAIN', flag):
                deploy.accept_new_work()
                self.assertFalse(flag.exists())
                deploy.accept_new_work()
                deploy.hold_new_work(['submission'], 120)
                self.assertFalse(flag.exists(), 'Restarting the submitter alone holds no imports or runs back')
            with patch.object(deploy, 'DRAIN', Path(directory)/'missing'/'.draining'):
                deploy.hold_new_work(['worker'], 120)  # An unwritable request must not stop a deployment.

    def test_a_job_database_the_worker_is_writing_counts_as_busy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'runtime/work').mkdir(parents=True)
            (root/'runtime/work/jobs.sqlite3').write_bytes(b'')
            with patch.object(deploy, 'APP', root), patch.object(deploy, 'run', return_value='0'), \
                 patch.object(deploy.sqlite3, 'connect', side_effect=sqlite3.OperationalError('database is locked')):
                self.assertEqual(deploy.active_jobs(['worker']), 1)

    def test_frontend_ignores_worker_reductions_and_plate_solves(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work = root/'runtime/work'; work.mkdir(parents=True)
            with sqlite3.connect(work/'jobs.sqlite3') as database:
                database.execute('CREATE TABLE jobs (state TEXT)')
                database.execute("INSERT INTO jobs VALUES ('running')")
            solve = work/'observation'; solve.mkdir()
            (solve/'plate-solve.json').write_text(json.dumps({'state':'solving'}))
            queries = []
            def query(*args, **kwargs):
                queries.append(args[-1]); return '0'
            with patch.object(deploy, 'APP', root), patch.object(deploy, 'run', side_effect=query):
                self.assertEqual(deploy.active_jobs(['web']), 0)
                self.assertNotIn('running', queries[-1])
                self.assertIn("state = 'uploading'", queries[-1])
                self.assertIn("submission->>'state' = 'submitting'", queries[-1])
                self.assertEqual(deploy.active_jobs(['worker']), 2)
                self.assertIn("'queued','running'", queries[-1])
                self.assertIn(deploy.BROWSER_RUN_UNAFFECTED, queries[-1])
                self.assertIn("state = 'uploading'", queries[-1])
                self.assertEqual(deploy.active_jobs(['web','worker']), 2)
                self.assertEqual(deploy.active_jobs(['submission']), 0)
                self.assertNotIn('uploading', queries[-1])
                self.assertNotIn('running', queries[-1])

    def test_web_waits_for_active_upload_or_submission(self):
        with patch.object(deploy, 'active_jobs', side_effect=[1, 0]) as jobs, \
             patch.object(deploy.time, 'sleep') as sleep:
            deploy.wait_until_idle(['web'])
        self.assertEqual(jobs.call_args_list[0].args, (['web'],))
        sleep.assert_called_once_with(20)

    def test_deploy_passes_only_changed_services_to_wait(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old, new = root/('b'*40), root/('a'*40)
            old.mkdir(); new.mkdir()
            (old/'native-runtime.json').write_text('{}')
            (root/'current').symlink_to(old)
            def signature(path, service):
                return 'new' if path == new and service == 'web' else 'unchanged'
            with patch.object(deploy, 'RELEASES', root), patch.object(deploy, 'SYSTEMD', root/'units'), \
                 patch.object(deploy, 'prepare_release', return_value={}), \
                 patch.object(deploy, 'service_signature', side_effect=signature), \
                 patch.object(deploy, 'wait_until_idle') as wait, \
                 patch.object(deploy, 'configure_service') as configure, \
                 patch.object(deploy, 'run') as run, patch.object(deploy, 'wait_healthy'), \
                 patch.object(deploy, 'prune_releases'):
                deploy.deploy(new, 'a'*40)
            wait.assert_called_once_with(['web'])
            configure.assert_called_once_with(new, 'web', {})
            self.assertEqual(run.call_args.args, ('systemctl', 'restart', 'exoplanet-world-web.service'))

    def test_per_frame_solve_supersedes_stale_legacy_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            observation = root / 'observation'
            observation.mkdir()
            record = {'reference_file': 'image.fits', 'frame_review_revision': 'revision', 'state': 'solving'}
            (observation / 'plate-solve.json').write_text(json.dumps(record))
            self.assertEqual(deploy.active_plate_solves(root), 1)
            identity = json.dumps(['image.fits', 'revision']).encode()
            keyed = observation / f'plate-solve-{hashlib.sha256(identity).hexdigest()}.json'
            keyed.write_text(json.dumps({**record, 'state': 'succeeded'}))
            self.assertEqual(deploy.active_plate_solves(root), 0)
            keyed.write_text(json.dumps(record))
            self.assertEqual(deploy.active_plate_solves(root), 1)

    def test_verification_has_no_deployment_side_effect(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            data = self.archive(root).read_bytes()
            with patch.object(deploy, 'RELEASES', root / 'releases'), \
                 patch.object(deploy.sys, 'stdin', type('Input', (), {'buffer': io.BytesIO(data)})()), \
                 patch.object(deploy, 'deploy') as apply:
                deploy.main(f'verify {"a" * 40} {hashlib.sha256(data).hexdigest()}')
                apply.assert_not_called()
                self.assertFalse((root / 'releases/current').exists())

    def test_release_keeps_private_environment_and_runtime_outside_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            app = root / 'app'
            app.mkdir()
            (app / '.env').write_text('private-test-configuration')
            (app / 'runtime').mkdir()
            (app / 'runtime/observation').write_bytes(b'original-test-input')
            data = self.archive(root).read_bytes()
            sha = 'a' * 40
            with patch.object(deploy, 'APP', app), patch.object(deploy, 'RELEASES', root / 'releases'), \
                 patch.object(deploy.sys, 'stdin', type('Input', (), {'buffer': io.BytesIO(data)})()), \
                 patch.object(deploy, 'deploy') as apply:
                deploy.main(f'deploy {sha} {hashlib.sha256(data).hexdigest()}')
                release = root / 'releases' / sha
                self.assertEqual((release / '.env').resolve(), app / '.env')
                self.assertEqual((release / 'runtime').resolve(), app / 'runtime')
                self.assertEqual((app / '.env').read_text(), 'private-test-configuration')
                self.assertEqual((app / 'runtime/observation').read_bytes(), b'original-test-input')
                apply.assert_called_once_with(release, sha)

    def test_frontend_must_match_host_and_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.native/web').mkdir(parents=True)
            (root / '.native/web/release.json').write_text(json.dumps({'sha': 'b'*40, 'platform': 'linux', 'arch': 'arm64'}))
            with patch.object(deploy.platform, 'machine', return_value='aarch64'):
                with self.assertRaisesRegex(ValueError, 'does not match'):
                    deploy.prepare_release(root, 'a'*40)

    def test_dependency_hash_changes_with_requirements(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = root / 'services/worker'
            service.mkdir(parents=True)
            (service / 'requirements.txt').write_text('exotic==4.3.1')
            original = deploy.dependency_key(root, 'worker')
            (service / 'requirements-production.txt').write_text('numpy==1.26.4')
            self.assertNotEqual(original, deploy.dependency_key(root, 'worker'))

    def test_release_without_native_runtime_manifest_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / ('b'*40)
            old.mkdir()
            (root / 'current').symlink_to(old)
            with patch.object(deploy, 'RELEASES', root), patch.object(deploy, 'prepare_release') as prepare:
                with self.assertRaisesRegex(RuntimeError, 'native runtime manifest'):
                    deploy.deploy(root / ('a'*40), 'a'*40)
                prepare.assert_not_called()

    def test_active_jobs_failure_never_restarts_services(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = root / ('a'*40)
            release.mkdir()
            (root / '.draining').write_text('9999999999')
            with patch.object(deploy, 'RELEASES', root), patch.object(deploy, 'SYSTEMD', root / 'units'), patch.object(deploy, 'DRAIN', root / '.draining'), \
                 patch.object(deploy, 'prepare_release', return_value={}), \
                 patch.object(deploy, 'wait_until_idle', side_effect=RuntimeError('active jobs')), \
                 patch.object(deploy, 'configure_service') as configure, patch.object(deploy, 'run') as run:
                with self.assertRaisesRegex(RuntimeError, 'active jobs'):
                    deploy.deploy(release, 'a'*40)
                configure.assert_not_called()
                run.assert_not_called()
                self.assertFalse((root / '.draining').exists(), 'A deferred deployment lets work start again')

    def test_failed_release_restores_native_service_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old, new, units = root / ('b'*40), root / ('a'*40), root / 'units'
            old.mkdir(); new.mkdir()
            (old / 'native-runtime.json').write_text('{}')
            (root / 'current').symlink_to(old)
            for service in deploy.SERVICES:
                file = units / f'exoplanet-world-{service}.service.d/release.conf'
                file.parent.mkdir(parents=True)
                file.write_text('previous-native-configuration')
            held = []
            with patch.object(deploy, 'RELEASES', root), patch.object(deploy, 'SYSTEMD', units), patch.object(deploy, 'DRAIN', root / '.draining'), \
                 patch.object(deploy, 'prepare_release', return_value={}), \
                 patch.object(deploy, 'service_signature', side_effect=['new','old']*3), \
                 patch.object(deploy, 'configure_service'), \
                 patch.object(deploy, 'run', side_effect=lambda *args, **kwargs: held.append((root / '.draining').exists()) or ''), \
                 patch.object(deploy, 'wait_until_idle'), \
                 patch.object(deploy, 'wait_healthy', side_effect=[RuntimeError('test failure'), None]):
                with self.assertRaisesRegex(RuntimeError, 'test failure'):
                    deploy.deploy(new, 'a'*40)
                self.assertTrue(held and all(held), 'No new work is taken while services restart')
                self.assertFalse((root / '.draining').exists(), 'Work starts again once the previous release is back')
                self.assertEqual((root / 'current').resolve(), old.resolve())
                for service in deploy.SERVICES:
                    self.assertEqual((units / f'exoplanet-world-{service}.service.d/release.conf').read_text(), 'previous-native-configuration')

    def test_retention_never_follows_runtime_symlinks_or_removes_active_release(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            releases, runtime = root / 'releases', root / 'runtime'
            releases.mkdir(); runtime.mkdir()
            (runtime / 'original.fits').write_bytes(b'scientific-data')
            for index, letter in enumerate('abcde'):
                release = releases / (letter*40)
                release.mkdir()
                (release / 'runtime').symlink_to(runtime)
                os.utime(release, (index+1, index+1))
            (releases / 'current').symlink_to(releases / ('a'*40))
            with patch.object(deploy, 'RELEASES', releases), patch.object(deploy, 'NATIVE', root / 'native'), patch.object(deploy, 'SYSTEMD', root / 'units'):
                deploy.prune_releases()
                self.assertTrue((releases / ('a'*40)).exists())
                self.assertFalse((releases / ('b'*40)).exists())
                self.assertEqual((runtime / 'original.fits').read_bytes(), b'scientific-data')


if __name__ == '__main__':
    unittest.main()
