import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from app.main import authorize
from app.lco_credentials import headers
from app.models import JobState, ReductionStatus
from app.store import JobStore
from local_runner.launch import requirements_current


class ProjectNameTests(unittest.TestCase):
    def test_service_token_uses_the_exoplanet_world_name(self):
        with patch.dict(os.environ, {"EXOPLANET_WORLD_WORKER_TOKEN": "current"}, clear=True):
            authorize("Bearer current")
            with self.assertRaises(HTTPException) as error:
                authorize("Bearer incorrect")
            self.assertEqual(error.exception.status_code, 401)
        with patch.dict(os.environ, {"EXOPLANET_WORLD_WORKER_TOKEN": ""}, clear=True):
            with self.assertRaises(HTTPException) as error:
                authorize("Bearer current")
            self.assertEqual(error.exception.status_code, 503)

    def test_startup_logs_are_read_from_the_work_root(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "EXOPLANET_WORLD_WORK_ROOT": str(Path(directory) / "current"),
        }, clear=True):
            store = JobStore()
            store.create(ReductionStatus(job_id="named", state=JobState.RUNNING, progress=20, message="Starting"))
            root = Path(directory) / "current/named"
            root.mkdir()
            (root / "exotic.log").write_text("EXOPLANET_WORLD_STAGE: 26\tChecking EXOTIC FITS 2 of 3\n")
            self.assertEqual(store.get("named").message, "Checking EXOTIC FITS 2 of 3")

    def test_lco_credentials_use_the_exoplanet_world_name(self):
        with patch.dict(os.environ, {"EXOPLANET_WORLD_LCO_API_TOKEN": "existing-private-token"}, clear=True):
            self.assertEqual(headers(), {"Authorization": "Token existing-private-token"})

    def test_helper_skips_reinstall_only_for_a_matching_stamp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stamp = root / "exoplanet-world-requirements.sha256"
            self.assertFalse(requirements_current(root, "same-requirements"))
            stamp.write_text("same-requirements")
            self.assertTrue(requirements_current(root, "same-requirements"))
            stamp.write_text("changed-requirements")
            self.assertFalse(requirements_current(root, "same-requirements"))
