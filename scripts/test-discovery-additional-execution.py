"""Exercise real worker termination, checkpoint reuse and corruption rejection."""
import json
import os
from pathlib import Path
import signal
import tempfile
import threading
import unittest
from unittest.mock import patch

import discovery_additional_execution as execution
from app.discovery import additional_pipeline


CHILD = '''
import hashlib,json,os,sys,time
from pathlib import Path
args=dict(zip(sys.argv[1::2],sys.argv[2::2]))
out=Path(args['--output']); key=args['--additional-task']
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
task=next(t for t in json.loads((out/'additional-plan.json').read_text())['tasks'] if t['id']==key)
payload={'task':task,'binding':{'plan_sha256':sha(out/'additional-plan.json'),
 'settings_sha256':sha(out/'settings.json')},'state':'checking','result':{'retained_measurement':17}}
path=out/'additional'/(key+'.json')
def save():
 value={'payload':payload,'sha256':hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()}
 temp=path.with_suffix('.tmp'); temp.write_text(json.dumps(value));temp.replace(path)
(out/(key+'.pid')).write_text(str(os.getpid()))
save()
if key=='slow' and not (out/'release').exists():time.sleep(60)
payload['state']='complete';save()
'''


class AdditionalExecutionTests(unittest.TestCase):
    def fixture(self, root):
        source, output = root / 'source', root / 'results'
        (source / 'scripts').mkdir(parents=True)
        (source / 'scripts/run-discovery-pipeline.py').write_text(CHILD)
        output.mkdir()
        execution.save(output / 'settings.json', {})
        execution.save(output / 'index.json', {})
        return source, output

    def run_fixture(self, source, output, tasks, seconds):
        with patch.object(execution, 'check_frozen', return_value={}), \
                patch.object(additional_pipeline, 'plan', return_value={'tasks': tasks}):
            return execution.run(output / 'manifest.json', source, output, {}, {}, {}, seconds=seconds, workers=2)

    def test_timeout_keeps_measurement_unresolved_and_completed_tasks_are_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.fixture(Path(directory))
            result = self.run_fixture(source, output, [{'id': 'slow'}, {'id': 'fast'}], .4)
            self.assertEqual(result['counts']['timeout_unresolved'], 1)
            self.assertEqual(result['counts']['complete'], 1)
            payload = execution.read(output / 'additional/slow.json')['payload']
            self.assertEqual(payload['state'], 'timeout_unresolved')
            self.assertEqual(payload['result']['retained_measurement'], 17)
            saved = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (output / 'additional').glob('*.json')}
            self.run_fixture(source, output, [{'id': 'slow'}, {'id': 'fast'}], .4)
            self.assertEqual(saved, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in saved})
            for path in output.glob('*.pid'):
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(path.read_text()), 0)

    def test_interrupt_reaps_worker_and_leaves_retryable_partial_measurement(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.fixture(Path(directory))
            timer = threading.Timer(.4, lambda: os.kill(os.getpid(), signal.SIGTERM))
            timer.start()
            try:
                with self.assertRaises(KeyboardInterrupt):
                    self.run_fixture(source, output, [{'id': 'slow'}], 10.)
            finally:
                timer.cancel(); timer.join()
            payload = execution.read(output / 'additional/slow.json')['payload']
            self.assertEqual(payload['state'], 'interrupted')
            self.assertEqual(payload['result']['retained_measurement'], 17)
            self.assertFalse((output / 'additional-complete.json').exists())
            with self.assertRaises(ProcessLookupError):
                os.kill(int((output / 'slow.pid').read_text()), 0)
            old_pid = (output / 'slow.pid').read_text()
            (output / 'release').touch()
            resumed = self.run_fixture(source, output, [{'id': 'slow'}], 10.)
            self.assertEqual(resumed['counts']['complete'], 1)
            self.assertNotEqual(old_pid, (output / 'slow.pid').read_text())

    def test_changed_saved_measurement_is_rejected_before_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.fixture(Path(directory))
            self.run_fixture(source, output, [{'id': 'fast'}], 2.)
            path = output / 'additional/fast.json'
            value = execution.read(path)
            value['payload']['result']['retained_measurement'] = 18
            execution.save(path, value)
            with self.assertRaisesRegex(ValueError, 'Published additional view changed'):
                self.run_fixture(source, output, [{'id': 'fast'}], 2.)


if __name__ == '__main__':
    unittest.main()
