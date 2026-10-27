"""Observe upstream trapezoid fit uncertainty failures without altering fits."""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', MPLBACKEND='Agg')
import hashlib
import importlib.util
import inspect
import json
from pathlib import Path
import shutil
import sys

source, output, plan_path = map(lambda value: Path(value).resolve(), sys.argv[1:4])
output.mkdir(parents=True, exist_ok=False)
spec = importlib.util.spec_from_file_location('catalog', source / 'scripts/benchmark-discovery-catalog.py')
catalog = importlib.util.module_from_spec(spec); spec.loader.exec_module(catalog)
catalog.initialize(source, output, 'uncertainty-diagnostic', 'current-survey')
import numpy as np
from leo_vetter import fits, oddeven
from leo_vetter.models import TrapezoidModel
from leo_vetter.utils import phasefold
from app.discovery.reports import json_numbers

host = next(h for h in json.loads(plan_path.read_text())['hosts'] if h['tic'] == '256418577')
calls = []
original = fits.minimize


def measured(function, params, *args, **kwargs):
    frame = inspect.currentframe().f_back
    tlc = frame.f_locals.get('tlc')
    caller = frame.f_code.co_name
    del frame
    result = original(function, params, *args, **kwargs)
    if getattr(tlc, 'planetno', None) == 1 and isinstance(getattr(function, '__self__', None), TrapezoidModel):
        t = kwargs['args'][0]
        p = result.params
        phase = abs(phasefold(t, p['per'].value, p['epo'].value))
        edge = p['qtran'].value / 2
        flat = edge * (1 - 2 * p['qin'].value)
        calls.append({'caller': caller, 'success': result.success, 'errorbars': result.errorbars,
                      'covariance_available': result.covar is not None, 'message': result.message,
                      'ndata': len(t), 'ingress_egress_samples': int(np.sum((phase > flat) & (phase <= edge))),
                      'redchi': result.redchi,
                      'parameters': {k: {'value': v.value, 'stderr': v.stderr, 'vary': v.vary,
                                          'minimum': v.min, 'maximum': v.max} for k, v in p.items()}})
    return result


fits.minimize = oddeven.minimize = measured
record = catalog.run_host(host, output)
catalog.write(output / 'result.json', record)
catalog.write(output / 'diagnostic.json', json_numbers({
    'scope': 'Read-only instrumentation of upstream fits for rank 1, TIC 256418577; no alternative fit or decision.',
    'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    'input_sha256': host['input_sha256'], 'calls': calls,
    'upstream_sha256': {str(Path(m.__file__).name): hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
                       for m in (fits, oddeven)}, 'state': record['state']}))
for path in (output / 'runtime', output / 'working'):
    shutil.rmtree(path, ignore_errors=True)
