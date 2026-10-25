# Offline Discovery covariance experiments

This package is a reproducible research tool. The application and installed
local helper do not import it. Its diagnostic rule is not a production review
policy, planet probability or calibrated false-alarm probability.

The [study report](../../docs/discovery-covariance-study.md) records the independent
accuracy test, costs, rejected rollout and canonical server evidence.

Use a Python 3.11 worker research environment. Add the optional dependency to an
isolated target, preserving the running helper's environment:

```sh
uv pip install --python .venv/bin/python --target /tmp/exoplanet-covariance-deps \
  --no-deps -r scripts/discovery_covariance/requirements.txt
PYTHONPATH=/tmp/exoplanet-covariance-deps .venv/bin/python \
  scripts/benchmark-discovery-covariance.py \
  --manifest /path/to/frozen-manifest.json --output /tmp/covariance-run --workers 3
```

Prepare inputs with `scripts/benchmark-discovery-quality.py`. This experiment
requires its blind 0.5–15 day reference options and SPOC extraction. It pins input,
source, scorer and environment identity. Labels and timing are joined only after
search; measured stellar inputs are explicitly allowlisted. Search failures keep
pre-search truth and coverage. `--resume` requires the identical frozen plan and
does not silently replace failed cases.

The precision tree reads version-dependent celerite factorization buffers. It has
an explicit memory budget and checks actual fitted covariances against public
native solves. The benchmark also retains original/fitted hypotheses separately.

Run the optional numerical and harness checks with the same dependency target:

```sh
PYTHONPATH=/tmp/exoplanet-covariance-deps .venv/bin/python -m unittest discover \
  -s services/worker/tests -p 'test_discovery_covariance*.py' -v
```

The recorded environment used NumPy 1.26.4, SciPy 1.14.1, Astropy 6.1.7,
Numba 0.59.1, celerite2 0.3.2 and batman 2.5.3 on ARM64. Numerical qualification
alone does not validate a new noise model, platform or decision policy on the sky.
