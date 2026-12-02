"""A finished observation returns to its review without losing its files."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.execution_workspace import write_json


class ReopenTests(unittest.TestCase):
    def test_only_a_finished_observation_with_frames_reopens_and_its_files_stay(self):
        from fastapi.testclient import TestClient
        from app.models import ReductionStatus, JobState
        from app.store import JobStore
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            'EXORELAY_WORK_ROOT': temporary + '/work', 'EXORELAY_DATA_ROOT': temporary + '/data', 'EXORELAY_WORKER_TOKEN': 'reopen-token',
        }):
            from app import main
            store = JobStore(); headers = {'Authorization': 'Bearer reopen-token'}
            with patch.object(main, 'store', store):
                client = TestClient(main.app)
                finished, failed, report = str(uuid4()), str(uuid4()), str(uuid4())
                for job, state in ((finished, JobState.SUCCEEDED), (failed, JobState.FAILED), (report, JobState.SUCCEEDED)):
                    root = store.path.parent / job; (root / 'output').mkdir(parents=True)
                    (root / 'output' / 'AAVSO_report.txt').write_text('#TYPE=EXOPLANET\n')
                    if job != report:
                        (root / 'dataset').mkdir()
                        write_json(root / 'observation-review.json', {'frames': []})
                    store.create(ReductionStatus(job_id=job, state=JobState.QUEUED, progress=1, message='Queued'))
                    store.update(job, state=state, progress=100, message='Done')
                self.assertEqual(client.post(f'/jobs/{finished}/reopen').status_code, 401)
                self.assertEqual(client.post(f'/jobs/{uuid4()}/reopen', headers=headers).status_code, 404)
                self.assertEqual(client.post(f'/jobs/{failed}/reopen', headers=headers).status_code, 409)
                self.assertEqual(client.post(f'/jobs/{report}/reopen', headers=headers).status_code, 409)
                with patch.object(main, 'workspace_busy', return_value=True):
                    self.assertEqual(client.post(f'/jobs/{finished}/reopen', headers=headers).status_code, 409)
                self.assertEqual(store.get(finished).state, JobState.SUCCEEDED)
                response = client.post(f'/jobs/{finished}/reopen', headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual((response.json()['state'], response.json()['progress'], response.json()['artifacts']), ('ready', 19, []))
                # Nothing is removed by reopening; the next run archives the earlier output itself.
                self.assertTrue((store.path.parent / finished / 'output' / 'AAVSO_report.txt').is_file())
                self.assertEqual(client.post(f'/jobs/{finished}/reopen', headers=headers).status_code, 409)


if __name__ == '__main__':
    unittest.main()
