"""Check cached/fresh native predictions and posterior parity on real saved features."""
import argparse
from pathlib import Path
import json
import os
import sys
import time

for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'MKL_NUM_THREADS'):
    os.environ[key] = '1'

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--source', required=True, type=Path)
parser.add_argument('--release-receipt', required=True, action='append', type=Path)
parser.add_argument('--candidate-directory', required=True, action='append', type=Path)
parser.add_argument('--output', required=True, type=Path)
args = parser.parse_args()
source = args.source.resolve()
sys.path.insert(0, str(source))

import numpy as np
import pandas as pd
import torch
from CandidateSet import ML_Classification as module
from CandidateSet.CandidateSet import CandidateSet
from discovery_raven_compat import install
from discovery_raven_inputs import save, sha, verify_release
from discovery_raven_models import ModelCache

torch.set_num_threads(1)
assets = verify_release(source, args.release_receipt)
install(module)
inputs, identities = [], []
for folder in args.candidate_directory:
    features = pd.read_csv(folder / 'Features_native.csv').set_index(['ticid', 'candidate'])
    som = np.load(folder / 'SOM_array_native.npy')
    priors = pd.read_csv(folder / 'Priors_native.csv').set_index(['ticid', 'candidate'])
    inputs.append((str(folder.resolve()), features, som, priors))
    identities.append({name: sha(folder / name) for name in
                       ('Features_native.csv', 'SOM_array_native.npy', 'Priors_native.csv')})


def run(row):
    name, features, som, priors = row
    np.random.seed(0)
    torch.manual_seed(0)
    start = time.monotonic()
    obj = module.Classify(features.copy(), som.copy(), ['GP', 'XGB'],
                          model_loc=source / 'TrainingSet/Output', model_suffix='_New')
    obj.multi_scenario_classification()
    candidate = CandidateSet.__new__(CandidateSet)
    candidate.candidate_classifications = obj.classifications
    candidate.priors = priors.copy()
    candidate.save_output = False
    candidate.validation()
    frames = {**obj.classifier_probabiltiies, 'mean': obj.classifications,
              'posteriors': candidate.validation_results}
    return frames, time.monotonic() - start


reference, timings = {}, []
for row in inputs:
    frames, seconds = run(row)
    reference[row[0]] = frames
    timings.append({'mode': 'fresh', 'case': row[0], 'seconds': seconds})
    print(json.dumps(timings[-1]), flush=True)

original_loaders = (module.load_trained_GP, module.load_trained_XGB)
with ModelCache(module, source, assets) as cache:
    for row in inputs + list(reversed(inputs)):
        frames, seconds = run(row)
        for name, frame in frames.items():
            pd.testing.assert_frame_equal(frame, reference[row[0]][name], check_exact=True)
        timings.append({'mode': 'cached', 'case': row[0], 'seconds': seconds, 'bitwise_equal': True})
        print(json.dumps(timings[-1]), flush=True)
    assert cache.loads == 16
    summary = cache.summary()
assert not cache.cache
assert (module.load_trained_GP, module.load_trained_XGB) == original_loaders

# Reject an altered receipt even when the model exists in a warm cache. Nothing
# in the upstream source/assets is changed by these failure-path checks.
bad_assets = dict(assets)
model = 'TrainingSet/Output/PLA-EB_New_GP.pt'
with ModelCache(module, source, bad_assets):
    module.load_trained_GP(source / model)
    bad_assets[model] = '0' * 64
    try:
        module.load_trained_GP(source / model)
    except ValueError as exc:
        assert 'differs from verified release' in str(exc)
    else:
        raise AssertionError('Changed model identity was accepted')
try:
    with ModelCache(module, source, assets):
        module.load_trained_GP(source.parent / 'outside.pt')
except ValueError as exc:
    assert 'outside verified release' in str(exc)
else:
    raise AssertionError('Model outside verified release was accepted')
assert (module.load_trained_GP, module.load_trained_XGB) == original_loaders
verify_release(source, args.release_receipt)
report = {'state': 'passed', 'scope': 'Exact cached/fresh real-feature inference and native posterior parity; not classification accuracy.',
          'inputs': identities, 'cache': summary, 'timings': timings,
          'guard_checks': ['changed_model_identity', 'outside_release', 'loader_restoration']}
save(args.output, report)
print(json.dumps({k: v for k, v in report.items() if k not in ('inputs', 'timings')}), flush=True)
