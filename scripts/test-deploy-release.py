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
            root = Path(directory)
            data = self.archive(root).read_bytes()
            import hashlib
            with patch.object(deploy, 'RELEASES', root / 'releases'), \
                 patch.object(deploy.sys, 'stdin', type('Input', (), {'buffer': io.BytesIO(data)})()), \
                 patch.object(deploy, 'deploy') as apply:
                deploy.main(f'verify {"a" * 40} {hashlib.sha256(data).hexdigest()}')
                apply.assert_not_called()
                self.assertFalse((root / 'releases/current').exists())


if __name__ == '__main__':
    unittest.main()
