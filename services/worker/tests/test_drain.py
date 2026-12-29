import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import drain
from app.models import ReductionRequest
from app.store import JobStore


class DrainTests(unittest.TestCase):
    def test_a_request_holds_only_until_its_time_and_never_for_long(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(drain.draining(root, 1000))
            (root / drain.FLAG).write_text("1120\n")
            self.assertTrue(drain.draining(root, 1000))
            self.assertFalse(drain.draining(root, 1120), "A receiver that stopped renewing its request no longer holds work back")
            (root / drain.FLAG).write_text(str(1000 + drain.LIMIT + 1))
            self.assertFalse(drain.draining(root, 1000), "A time too far ahead is not a deployment's request")
            (root / drain.FLAG).write_text("soon")
            self.assertFalse(drain.draining(root, 1000))

    def test_new_work_is_refused_and_nothing_is_recorded_while_a_deployment_waits(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": tmp}):
            from app import main
            store = JobStore()
            request = ReductionRequest(job_id="held", archive_path="held/input.zip", inspect_only=True)
            with patch.object(main, "store", store), patch.object(main.executions, "submit") as submit, patch.object(main, "require_capacity"):
                (Path(tmp) / drain.FLAG).write_text(str(main.time.time() + 120))
                for start in (lambda: main.create_job(request, None), lambda: main.start_job("held", None, None),
                              lambda: main.restore_observation_inputs("00000000-0000-4000-8000-000000000000", None),
                              lambda: main.reopen_job("00000000-0000-4000-8000-000000000000", None),
                              lambda: main.start_refit("00000000-0000-4000-8000-000000000000", None, None),
                              lambda: main.start_filter_refit("00000000-0000-4000-8000-000000000000", None, None)):
                    with self.assertRaises(main.HTTPException) as refused:
                        start()
                    self.assertEqual((refused.exception.status_code, refused.exception.detail), (409, drain.MESSAGE))
                self.assertIsNone(store.get("held"))
                submit.assert_not_called()
                (Path(tmp) / drain.FLAG).unlink()
                main.create_job(request, None)
                self.assertEqual(submit.call_count, 1)


if __name__ == "__main__":
    unittest.main()
