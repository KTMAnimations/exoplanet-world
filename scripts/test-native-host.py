import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('native_host', Path(__file__).with_name('install-native-host.py'))
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


class NativeHostTests(unittest.TestCase):
    def test_old_settings_upgrade_without_overwriting_explicit_current_values(self):
        original = {'EXORELAY_WORK_ROOT': '/existing/work', 'EXORELAY_SESSION_SECRET': 'old-secret',
                    'EXOPLANET_WORLD_SESSION_SECRET': '', 'DATABASE_URL': 'existing-database'}
        upgraded = host.canonical_environment(original)
        self.assertEqual(upgraded, {'EXOPLANET_WORLD_WORK_ROOT': '/existing/work',
                                   'EXOPLANET_WORLD_SESSION_SECRET': '', 'DATABASE_URL': 'existing-database'})
        self.assertEqual(original['EXORELAY_SESSION_SECRET'], 'old-secret')

    def test_systemd_environment_round_trip_preserves_sensitive_characters(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'service.env'
            values = {'VALUE': 'spaces "quotes" \\slashes $dollars', 'EMPTY': ''}
            host.environment_file(file, values)
            self.assertEqual(host.read_environment(file), values)
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)

    def test_sql_password_is_not_in_argv_or_error_message(self):
        result = type('Result', (), {'returncode': 1, 'stderr': 'private-sql', 'stdout': ''})()
        with patch.object(host.subprocess, 'run', return_value=result) as run:
            with self.assertRaisesRegex(RuntimeError, 'private SQL was not logged'):
                host.postgres('private-sql', database='postgres')
            self.assertNotIn('private-sql', run.call_args.args[0])

    def test_docker_retirement_requires_verified_migration(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(host, 'CONFIG', Path(directory)), patch.object(host, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'Verified native cutover'):
                host.retire_docker()
            run.assert_not_called()

    def test_cutover_rejects_unvalidated_revision(self):
        for sha in ('main', '../data', 'a'*40 + '; touch /tmp/oops'):
            with self.assertRaises(ValueError):
                host.cutover(sha)


if __name__ == '__main__':
    unittest.main()
