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
    def test_service_tokens_accept_both_names_and_current_name_takes_precedence(self):
        for values, accepted in [
            ({"EXORELAY_WORKER_TOKEN": "existing"}, "existing"),
            ({"EXOPLANET_WORLD_WORKER_TOKEN": "current"}, "current"),
            ({"EXORELAY_WORKER_TOKEN": "existing", "EXOPLANET_WORLD_WORKER_TOKEN": "current"}, "current"),
        ]:
            with self.subTest(values=list(values)), patch.dict(os.environ, values, clear=True):
                authorize("Bearer " + accepted)
                with self.assertRaises(HTTPException) as error:
                    authorize("Bearer incorrect")
                self.assertEqual(error.exception.status_code, 401)
        with patch.dict(os.environ, {"EXORELAY_WORKER_TOKEN": "existing", "EXOPLANET_WORLD_WORKER_TOKEN": ""}, clear=True):
            with self.assertRaises(HTTPException) as error:
                authorize("Bearer existing")
            self.assertEqual(error.exception.status_code, 503)

    def test_existing_and_current_startup_logs_work_with_either_work_root_name(self):
        for prefix in ["EXOPLANET_WORLD", "EXORELAY"]:
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                "EXORELAY_WORK_ROOT": str(Path(directory) / "old"),
                "EXOPLANET_WORLD_WORK_ROOT": str(Path(directory) / "current"),
            }, clear=True):
                store = JobStore()
                store.create(ReductionStatus(job_id="named", state=JobState.RUNNING, progress=20, message="Starting"))
                root = Path(directory) / "current/named"
                root.mkdir()
                (root / "exotic.log").write_text(prefix + "_STAGE: 26\tChecking EXOTIC FITS 2 of 3\n")
                self.assertEqual(store.get("named").message, "Checking EXOTIC FITS 2 of 3")
                self.assertFalse((Path(directory) / "old").exists())

    def test_lco_credentials_keep_the_same_token_after_configuration_rename(self):
        for values in [{"EXORELAY_LCO_API_TOKEN": "existing-private-token"},
                       {"EXOPLANET_WORLD_LCO_API_TOKEN": "existing-private-token"},
                       {"EXORELAY_LCO_API_TOKEN": "previous-private-token", "EXOPLANET_WORLD_LCO_API_TOKEN": "existing-private-token"}]:
            with self.subTest(keys=list(values)), patch.dict(os.environ, values, clear=True):
                self.assertEqual(headers(), {"Authorization": "Token existing-private-token"})

    def test_helper_adopts_a_matching_old_stamp_without_reinstalling_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "exorelay-requirements.sha256"
            current = root / "exoplanet-world-requirements.sha256"
            old.write_text("same-requirements")
            self.assertTrue(requirements_current(root, "same-requirements"))
            self.assertEqual(current.read_text(), "same-requirements")
            current.write_text("changed-requirements")
            self.assertFalse(requirements_current(root, "same-requirements"))
            self.assertTrue(old.exists())
