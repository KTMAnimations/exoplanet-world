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
            with patch.dict(os.environ, {"EXORELAY_AAVSO_SESSION_ROOT": root, "EXORELAY_SUBMISSION_TOKEN": secret}, clear=True):
                credentials.save(owner, "user@example.test", "private-password", "TEST")
                before = credentials.path(owner).read_bytes()
            with patch.dict(os.environ, {"EXOPLANET_WORLD_AAVSO_SESSION_ROOT": root, "EXOPLANET_WORLD_SUBMISSION_TOKEN": secret}, clear=True):
                self.assertEqual(credentials.load(owner)["password"], "private-password")
                self.assertEqual(credentials.path(owner).read_bytes(), before)

    def test_encrypted_owner_bound_login_can_be_claimed_and_removed(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXORELAY_AAVSO_SESSION_ROOT": root, "EXORELAY_SUBMISSION_TOKEN": "test-private-encryption-token-123"}):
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
