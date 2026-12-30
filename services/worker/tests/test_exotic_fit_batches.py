import ast
from collections import Counter
import json
from unittest.mock import Mock, patch

import numpy as np
import pytest

from app import exotic_fit_batches as batches
from app.exotic_fit_rows import capture_fit_rows
from app.exotic_fitting import guarded_lightcurve
from test_exotic_fitting import SOURCE, lc_fitter, native_fit, transit


def replay(submit=None, *, elapsed=100.):
    rng = np.random.default_rng(904)
    time = 2459928.8 + np.linspace(-.07, .07, 60)
    params = dict(rprs=.15, aRs=6., pPer=2.15, inc=88., ecc=.12, omega=90.,
                  midT=2459928.8, midTUnc=.001, pPerUnc=.000001)
    ld = [.4, .1, .1, 0.]
    curve = transit(time, dict(rprs=.15, ars=6., per=2.15, inc=88., ecc=.12, omega=90.,
                               tmid=2459928.8, u0=.4, u1=.1, u2=.1, u3=0.))
    mass = np.linspace(1., 1.4, len(time))
    jd = time.copy()
    shape = len(time), 1, 4
    aperture = {key: rng.normal(1., .002, shape) for key in ("target", "comp1", "comp2")}
    aperture["target"] *= curve[:, None, None]
    aperture["target"][11] *= 1.2
    aperture["comp2"][::5] = np.nan
    candidate = capture_fit_rows(native_fit(), optimize=True)
    fit = guarded_lightcurve(candidate, Counter())
    release = Mock()
    cache = candidate.__globals__["lc_fitter"].__wrapped__
    records = []
    state = np.random.get_state()
    try:
        np.random.seed(20261230)
        with (patch.object(batches, "host_submit", submit), patch.object(batches, "host_close", release),
              patch.object(batches, "perf_counter", side_effect=[0., elapsed])):
            plan = batches.schedule(candidate)
            for an in range(4):
                if plan is not None:
                    plan.prepare(0, an, time, jd, mass, aperture, 2, ld, params, 1, 4)
                target = aperture["target"][:, 0, an]
                for star in (None, "comp1", "comp2"):
                    comp = aperture[star][:, 0, an] if star else np.ones(len(time))
                    use = np.isfinite(comp)
                    result, x, y = fit(time[use], target[use], comp[use], mass[use], ld, params, jd[use],
                                       _source_indices=np.flatnonzero(use))
                    records.append((result.parameters, result.prior, result.errors,
                                    *(v.tobytes() for v in (x, y, result._source_rows, result.model,
                                                           result.transit, result.residuals, result.airmass_model))))
            if plan is not None:
                plan.close()
                release.assert_called_once()
        return (records, np.random.bytes(4096)), cache.hits
    finally:
        np.random.set_state(state)


def test_exact_results_masked_comparison_and_random_stream():
    expected, hits = replay()
    assert hits == 0
    with patch.object(batches, "_solver", return_value=lc_fitter.fit_LM):
        kernel = batches.worker_kernel()

    def submit(payload, offsets, errors):
        assert offsets[0] == 0 and offsets[-1] == len(payload)
        assert np.all(np.diff(offsets) > 0)
        return kernel(payload, len(offsets) - 1, json.loads(errors))

    actual, hits = replay(submit)
    assert actual == expected
    assert hits == 9


def test_invalid_or_unavailable_workers_leave_the_serial_result():
    expected, _ = replay()
    for response in (None, b"short", np.zeros((9, 10)), np.full((9, 10), np.nan), RuntimeError("lost worker")):
        submit = Mock(side_effect=response) if isinstance(response, Exception) else Mock(return_value=response)
        actual, hits = replay(submit)
        assert actual == expected and hits == 0
        submit.assert_called_once()


def test_short_search_avoids_worker_setup():
    submit = Mock()
    assert replay(submit, elapsed=.005) == replay()
    submit.assert_not_called()


def test_pinned_plan_only_applies_to_aperture_loop():
    tree = ast.parse(SOURCE.read_text())
    batches.add_prefetch(tree)
    assert "_fit_batches" not in ast.unparse(tree)
    with patch.object(batches, "host_submit", Mock()):
        batches.add_prefetch(tree)
    assert ast.unparse(tree).count("_fit_batches.prepare(") == 1


def test_worker_rejects_oversized_or_incomplete_packets():
    with patch.object(batches, "_solver", return_value=Mock()):
        kernel = batches.worker_kernel()
    for array, count in ((np.ones(3), 129), (np.ones(4), 1), (np.ones(210_000), 1)):
        with pytest.raises(ValueError):
            kernel(array, count, np.geterr())
