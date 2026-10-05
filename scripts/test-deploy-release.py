"""Non-mutating deployment safety tests: all archives live in TemporaryDirectory."""
import importlib.util
import io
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
            for name in ['docker-compose.yml', 'Dockerfile', 'package.json', 'package-lock.json', '.env.example', *(extra or [])]:
                member = tarfile.TarInfo(name)
                member.size = 2
                bundle.addfile(member, io.BytesIO(b'{}'))
        return file

    def test_valid_commit_and_checksum_only(self):
        self.assertEqual(deploy.parse_command(f'deploy {"a" * 40} {"b" * 64}')[0], 'deploy')
        for command in ['bash', 'probe extra', 'deploy main any', f'deploy {"a"*40} {"b"*64}; id', 'verify ../x x']:
            with self.assertRaises(ValueError):
                deploy.parse_command(command)

    def test_release_accepts_example_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            deploy.validate_archive(self.archive(Path(directory)))

    def test_private_runtime_and_unsafe_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ['.env', '.env.production', 'nested/.env.local', 'runtime/work/data', '.git/config', '../oops', '/etc/passwd']:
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

    def test_verification_has_no_deployment_side_effect(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            data = self.archive(root).read_bytes()
            import hashlib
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
            (app / 'runtime' / 'observation').write_bytes(b'original-test-input')
            data = self.archive(root).read_bytes()
            import hashlib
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

    @staticmethod
    def images(*args, **_kwargs):
        if args[:2] == ('docker', 'inspect'):
            return 'previous-image'
        if args[:3] == ('docker', 'image', 'inspect'):
            return 'new-image'
        return ''

    def test_healthy_release_promotes_only_application_services(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            releases = root / 'releases'
            release = releases / ('a' * 40)
            release.mkdir(parents=True)
            with patch.object(deploy, 'APP', root / 'app'), patch.object(deploy, 'RELEASES', releases), \
                 patch.object(deploy, 'run', side_effect=self.images), \
                 patch.object(deploy, 'compose') as compose, patch.object(deploy, 'healthy', return_value=True), \
                 patch.object(deploy, 'wait_until_idle') as idle:
                deploy.deploy(release, 'a' * 40)
                self.assertEqual((releases / 'current').resolve(), release)
                idle.assert_called_once()
                self.assertEqual(compose.call_args.args[-3:], ('worker', 'submission', 'web'))
                self.assertIn('--no-deps', compose.call_args.args)
                self.assertIn('--no-build', compose.call_args.args)
                images = json_load(release / 'deploy-images.json')
                self.assertEqual(set(images['services']), {'worker', 'submission', 'web'})

    def test_failed_release_restores_images_without_promoting_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            releases = root / 'releases'
            previous = releases / ('b' * 40)
            release = releases / ('a' * 40)
            previous.mkdir(parents=True)
            release.mkdir()
            (releases / 'current').symlink_to(previous)
            with patch.object(deploy, 'APP', root / 'app'), patch.object(deploy, 'RELEASES', releases), \
                 patch.object(deploy, 'run', side_effect=self.images) as run, \
                 patch.object(deploy, 'compose', side_effect=['', RuntimeError('test health failure')]), \
                 patch.object(deploy, 'healthy', return_value=True), patch.object(deploy, 'wait_until_idle'):
                with self.assertRaisesRegex(RuntimeError, 'test health failure'):
                    deploy.deploy(release, 'a' * 40)
                self.assertEqual((releases / 'current').resolve(), previous)
                self.assertFalse((previous / 'deploy-rollback.json').exists())
                self.assertTrue(any('deploy-rollback.json' in str(call) for call in run.call_args_list))

    def test_active_jobs_failure_never_restarts_services(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            release = root / 'releases' / ('a' * 40)
            release.mkdir(parents=True)
            with patch.object(deploy, 'APP', root / 'app'), patch.object(deploy, 'RELEASES', root / 'releases'), \
                 patch.object(deploy, 'run', side_effect=self.images), patch.object(deploy, 'compose') as compose, \
                 patch.object(deploy, 'wait_until_idle', side_effect=RuntimeError('active jobs')):
                with self.assertRaisesRegex(RuntimeError, 'active jobs'):
                    deploy.deploy(release, 'a' * 40)
                self.assertEqual(compose.call_count, 1)
                self.assertEqual(compose.call_args.args[1], 'build')
                self.assertFalse((root / 'releases/current').exists())


def json_load(path):
    import json
    return json.loads(path.read_text())


if __name__ == '__main__':
    unittest.main()
