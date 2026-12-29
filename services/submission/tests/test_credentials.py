import os
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app import credentials


class SavedCredentialsTests(unittest.TestCase):
    def test_renaming_configuration_keeps_saved_credentials_decryptable(self):
        with tempfile.TemporaryDirectory() as root:
            owner = uuid4()
            secret = "unchanged-private-encryption-token-123"
            with patch.dict(os.environ, {"EXOPLANET_WORLD_AAVSO_SESSION_ROOT": root, "EXOPLANET_WORLD_SUBMISSION_TOKEN": secret}, clear=True):
                credentials.save(owner, "user@example.test", "private-password", "TEST")
                before = credentials.path(owner).read_bytes()
            with patch.dict(os.environ, {"EXOPLANET_WORLD_AAVSO_SESSION_ROOT": root, "EXOPLANET_WORLD_SUBMISSION_TOKEN": secret}, clear=True):
                self.assertEqual(credentials.load(owner)["password"], "private-password")
                self.assertEqual(credentials.path(owner).read_bytes(), before)

    def test_encrypted_owner_bound_login_can_be_claimed_and_removed(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXOPLANET_WORLD_AAVSO_SESSION_ROOT": root, "EXOPLANET_WORLD_SUBMISSION_TOKEN": "test-private-encryption-token-123"}):
            pending, canonical, other = uuid4(), uuid4(), uuid4()
            credentials.save(pending, "user@example.com", "private-password", "TEST")
            data = credentials.path(pending).read_bytes()
            self.assertNotIn(b"private-password", data)
            self.assertNotIn(b"user@example.com", data)
            self.assertEqual(credentials.path(pending).stat().st_mode & 0o777, 0o600)
            self.assertEqual(credentials.load(pending)["password"], "private-password")
            self.assertIsNone(credentials.load(other))
            credentials.path(other).write_bytes(data)
            self.assertIsNone(credentials.load(other))
            credentials.claim(pending, canonical)
            self.assertIsNone(credentials.load(pending))
            self.assertEqual(credentials.load(canonical)["observer_code"], "TEST")
            credentials.delete(canonical)
            self.assertIsNone(credentials.load(canonical))


class RememberedDeviceTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        environment = patch.dict(os.environ, {"EXOPLANET_WORLD_AAVSO_SESSION_ROOT": self.root.name, "EXOPLANET_WORLD_SUBMISSION_TOKEN": "test-private-encryption-token-123"})
        environment.start(); self.addCleanup(environment.stop)
        self.state = {"cookies": [{"name": "auth0", "value": "private-cookie", "domain": "auth.aavso.org"}], "origins": []}

    def test_cookies_are_kept_only_for_a_remembered_login_of_the_same_account(self):
        owner = uuid4()
        credentials.save_device(owner, self.state)
        self.assertFalse(credentials.device_path(owner).exists())
        credentials.save(owner, "User@Example.com", "private-password", "TEST")
        credentials.save_device(owner, self.state)
        self.assertNotIn(b"private-cookie", credentials.device_path(owner).read_bytes())
        self.assertEqual(credentials.device_path(owner).stat().st_mode & 0o777, 0o600)
        self.assertEqual(credentials.load_device(owner, " user@example.com "), self.state)
        self.assertIsNone(credentials.load_device(owner, "other@example.com"))
        self.assertIsNone(credentials.load_device(uuid4(), "user@example.com"))
        with patch("app.credentials.time.time", return_value=__import__("time").time() + credentials.DEVICE_SECONDS + 60):
            self.assertIsNone(credentials.load_device(owner, "user@example.com"))

    def test_the_observer_lookup_is_kept_with_the_device_and_bound_to_the_same_login(self):
        owner = uuid4()
        lookup = {"token_sha256": "ab" * 32, "code": "TEST", "payload": {"obscode": "TEST"}, "checked_at": 1.0}
        credentials.save(owner, "user@example.com", "private-password", "TEST")
        credentials.save_device(owner, self.state)
        self.assertIsNone(credentials.load_identity(owner, "user@example.com"))
        credentials.save_device(owner, self.state, lookup)
        self.assertNotIn(b"TEST", credentials.device_path(owner).read_bytes())
        self.assertEqual(credentials.load_identity(owner, "User@Example.com"), lookup)
        self.assertEqual(credentials.load_device(owner, "user@example.com"), self.state)
        self.assertIsNone(credentials.load_identity(owner, "other@example.com"))
        self.assertIsNone(credentials.load_identity(uuid4(), "user@example.com"))

    def test_claiming_moves_the_device_and_forgetting_the_login_removes_it(self):
        pending, canonical = uuid4(), uuid4()
        lookup = {"token_sha256": "ab" * 32, "code": "TEST", "payload": {"obscode": "TEST"}, "checked_at": 1.0}
        credentials.save(pending, "user@example.com", "private-password", "TEST")
        credentials.save_device(pending, self.state, lookup)
        credentials.claim(pending, canonical)
        self.assertIsNone(credentials.load_device(pending, "user@example.com"))
        self.assertEqual(credentials.load_device(canonical, "user@example.com"), self.state)
        self.assertEqual(credentials.load_identity(canonical, "user@example.com"), lookup)
        credentials.delete(canonical)
        self.assertFalse(credentials.device_path(canonical).exists())
