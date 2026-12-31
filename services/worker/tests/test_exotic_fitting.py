import ast
from collections import Counter
import copy
import importlib.util
import json
import logging
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import warnings

import numpy as np
from scipy.signal import savgol_filter
from exotic.api.elca import lc_fitter, transit

from app.exotic_fitting import NO_USABLE_FIT, guarded_entry, guarded_fitting, guarded_lightcurve, guard_selection
from app.exotic_candidates import candidate_clip
from app.exotic_fit_rows import align_selected_fit
from app.exotic_fit_progress import reporting_candidates, read_progress


SOURCE = Path(importlib.util.find_spec("exotic.exotic").origin)


def native_fit():
    names = {"sigma_clip", "fit_lightcurve"}
    body = [node for node in ast.parse(SOURCE.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = dict(np=np, savgol_filter=savgol_filter, lc_fitter=lc_fitter, log_info=Mock())
    exec(compile(ast.Module(body=body, type_ignores=[]), str(SOURCE), "exec"), namespace)
    return namespace["fit_lightcurve"]


def selection_loop(guarded, fit, *, empty_comparison=False):
    main = next(node for node in ast.parse(SOURCE.read_text()).body
                if isinstance(node, ast.FunctionDef) and node.name == "main")
    #replay pinned psf and aperture loops
    statements = next(value for node in ast.walk(main) for _, value in ast.iter_fields(node)
        if isinstance(value, list) and any(isinstance(s, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "photometry_info" for t in s.targets) for s in value))
    start = next(i for i, node in enumerate(statements) if isinstance(node, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "photometry_info" for t in node.targets))
    end = next(i for i in range(start, len(statements)) if isinstance(statements[i], ast.If)
               and ast.unparse(statements[i].test) == "photometry_info['min_aperture'] == 0")
    target_flux = next(node for node in reversed(statements[:start]) if isinstance(node, ast.Assign)
                       and any(isinstance(t, ast.Name) and t.id == "tFlux" for t in node.targets))
    main.body = [target_flux] + statements[start:end+1] + [ast.Return(value=ast.Name(id="photometry_info", ctx=ast.Load()))]
    tree = ast.fix_missing_locations(ast.Module(body=[main], type_ignores=[]))
    if guarded:
        tree = guard_selection(tree)
    n = 30
    pixels = np.ones((n, 7))
    aper = np.full((n, 2, 2), 10.)
    comp = aper.copy()
    if empty_comparison:
        comp[:, 0, 0] = np.nan
    namespace = dict(np=np, copy=copy, fit_lightcurve=fit, _align_selected_fit=align_selected_fit,
        times=2459928.8+np.arange(n)/1000, jd_times=2459928.8+np.arange(n)/1000,
        airmass=np.linspace(1, 1.4, n), ld=[.4,.1,.1,0], pDict={}, sigma=1.5,
        exotic_infoDict={"comp_stars":[[10,10],[20,20]]}, vsp_list=[], vsp_num=[],
        ref_flux={}, flux_values={}, centroid_positions={}, log=logging.getLogger(__name__), log_info=Mock(),
        psf_data={"target":pixels, "comp1":pixels.copy(), "comp2":pixels.copy()},
        aper_data={"target":aper, "comp1":comp, "comp2":aper.copy()}, apers=[3.,4.], annuli=[6.,7.])
    exec(compile(tree, str(SOURCE), "exec"), namespace)
    return namespace["main"]


class CandidateFittingTests(unittest.TestCase):
    def test_orbit_nonconvergence_rejects_only_the_failed_trial(self):
        from pylightcurve.models.exoplanet_lc import planet_orbit

        def failed_trial(times, *args):
            with np.errstate(invalid="ignore"):
                planet_orbit(.381073, 3., .19, 90.6, 46.7, np.nan, times)

        samples = np.arange(30, dtype=float)
        skipped = Counter()
        with self.assertRaisesRegex(RuntimeError, "10000 loops"):
            guarded_lightcurve(failed_trial, skipped)(samples)
        self.assertFalse(skipped)

        def trial(times, *args):
            if not skipped:
                return failed_trial(times)
            result = SimpleNamespace(bounds={}, parameters={}, residuals=np.resize([.01, -.01], len(times)),
                                     data=np.ones(len(times)), time=times.copy(), _source_rows=np.arange(len(times)))
            return result, np.ones(len(times)), np.ones(len(times))

        trial._validated_candidate = True
        result = selection_loop(True, guarded_lightcurve(trial, skipped))()
        self.assertIsNotNone(result["best_fit_lc"])
        self.assertEqual(sum(skipped.values()), 1)
        failed_trial._validated_candidate = True
        with self.assertRaisesRegex(ValueError, NO_USABLE_FIT):
            selection_loop(True, guarded_lightcurve(failed_trial, Counter()))()

    def test_unrelated_runtime_errors_still_stop_validated_trials(self):
        for message in ("Failed to find a solution in 10000 loops", "backend unavailable"):
            trial = Mock(side_effect=RuntimeError(message))
            trial._validated_candidate = True
            with self.subTest(message=message), self.assertRaisesRegex(RuntimeError, message):
                guarded_lightcurve(trial, Counter())(np.arange(30, dtype=float))

    def test_actual_native_nan_cadence_crash_is_reproduced_and_skipped(self):
        original = native_fit()
        skipped = Counter()
        guarded = guarded_lightcurve(original, skipped)
        for times in [np.array([]), np.array([2459928.8])]:
            with self.subTest(samples=len(times)), warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                with self.assertRaisesRegex(ValueError, "cannot convert float NaN to integer"):
                    original(times, times, times, times, [], {}, times)
                self.assertEqual(guarded(times, times, times, times, [], {}, times), (None,None,None))
        self.assertEqual(skipped, {"fewer than two timestamps":2})

    def test_nonfinite_and_identical_times_do_not_reach_native_cadence_division(self):
        original = Mock()
        skipped = Counter()
        guarded = guarded_lightcurve(original, skipped)
        for times in [[1,np.nan], [1,np.inf], [1,1]]:
            self.assertEqual(guarded(np.asarray(times)), (None,None,None))
        original.assert_not_called()
        self.assertEqual(skipped, {"nonfinite timestamps":2,"no positive finite cadence":1})

    def test_valid_photometry_retains_exact_native_fit_and_input_arrays(self):
        times = 2459928.8 + np.linspace(-.07,.07,80)
        parameters = dict(rprs=.15, aRs=6., pPer=2.15, inc=88., ecc=0., omega=90.,
                          midT=2459928.8, midTUnc=.001, pPerUnc=.000001)
        ld = [.4,.1,.1,0.]
        model = transit(times, dict(rprs=.15,ars=6.,per=2.15,inc=88.,ecc=0.,omega=90.,
                                   tmid=2459928.8,u0=.4,u1=.1,u2=.1,u3=0.))
        comparison = np.full(80, 10000.)
        target = comparison * model + np.random.default_rng(4).normal(0, 10, 80)
        airmass = np.linspace(1.,1.4,80)
        args = times,target,comparison,airmass,ld,parameters,times.copy()
        before = [x.tobytes() for x in args if isinstance(x,np.ndarray)]
        original = native_fit()
        rng = np.random.get_state()
        try:
            np.random.seed(12)
            expected = original(*args)
            np.random.seed(12)
            actual = guarded_lightcurve(original, Counter())(*args)
        finally:
            np.random.set_state(rng)
        for key in ["time","data","dataerr","residuals","transit"]:
            self.assertEqual(getattr(actual[0],key).tobytes(), getattr(expected[0],key).tobytes())
        self.assertEqual(actual[0].parameters, expected[0].parameters)
        for index in [1,2]:
            self.assertEqual(actual[index].tobytes(), expected[index].tobytes())
        self.assertEqual([x.tobytes() for x in args if isinstance(x,np.ndarray)], before)

    def test_candidate_clipping_has_identical_masks_and_random_sequence(self):
        native = native_fit().__globals__["sigma_clip"]
        fast = candidate_clip(ast.parse(SOURCE.read_text()), native)
        self.assertIsNot(fast, native)
        rng = np.random.default_rng(48)
        state = np.random.get_state()
        try:
            for n in [4, 25, 31, 32, 33, 128, 387, 514]:
                data = rng.normal(1., .003, n)
                data[::13] = np.nan
                data[2::25] += .04
                for sample in (data, data.astype("float32")):
                    with self.subTest(length=n, dtype=sample.dtype):
                        np.random.seed(n)
                        expected = native(sample, dt=9)
                        following = np.random.bytes(4096)
                        np.random.seed(n)
                        np.testing.assert_array_equal(fast(sample, dt=9), expected)
                        self.assertEqual(np.random.bytes(4096), following)
        finally:
            np.random.set_state(state)

    def test_nonfinite_bootstrap_preserves_warnings_and_draws(self):
        from app import exotic_candidates as candidates
        native = native_fit().__globals__["sigma_clip"]
        assert not candidates._quiet_arithmetic()
        state = np.random.get_state()
        series = np.ones(77)
        mixed = np.linspace(-1., 1., 77)
        mixed[0], mixed[3], mixed[7] = np.inf, -np.inf, np.nan

        def clipped(clip):
            np.random.seed(97)
            with warnings.catch_warnings(record=True) as records:
                warnings.simplefilter("always")
                mask = clip(series, dt=9)
            messages = [(w.category, str(w.message), w.filename, w.lineno) for w in records]
            return mask.tobytes(), np.random.bytes(4096), messages

        try:
            for residuals, calls in [(mixed, 1), (np.full(77, np.nan), 101)]:
                with (patch.dict(native.__globals__, savgol_filter=lambda *a, **kw: residuals),
                      patch.object(candidates, "_quiet_arithmetic", return_value=True), np.errstate(all="ignore")):
                    actual = candidate_clip(ast.parse(SOURCE.read_text()), native)
                    expected = clipped(native)
                    with patch.object(np.random, "choice", wraps=np.random.choice) as draw:
                        self.assertEqual(clipped(actual), expected)
                        self.assertEqual(draw.call_count, calls)
            with np.errstate(invalid="raise"):
                self.assertIsNone(candidates._bootstrap_widths(mixed))
        finally:
            np.random.set_state(state)

    def test_search_defers_diagnostics_and_retains_native_objects(self):
        times = 2459928.8 + np.linspace(-.07, .07, 80)
        params = dict(rprs=.15, aRs=6., pPer=2.15, inc=88., ecc=0., omega=90.,
                      midT=2459928.8, midTUnc=.001, pPerUnc=.000001)
        target = np.random.default_rng(17).normal(10000., 10., 80)
        args = times, target, np.full(80, 10000.), np.linspace(1., 1.4, 80), [.4, .1, .1, 0.], params, times
        original = native_fit()
        namespace = original.__globals__
        clip = namespace["sigma_clip"]
        state = np.random.get_state()
        try:
            np.random.seed(42)
            expected, *_ = original(*args)
            np.random.seed(42)
            with guarded_fitting(namespace):
                trial, *_ = namespace["fit_lightcurve"](*args)
                self.assertNotIn("transit_upsample", vars(trial))
                self.assertNotIn("duration_expected", vars(trial))
                self.assertIs(namespace["sigma_clip"], clip)
                retained = copy.deepcopy(trial)
        finally:
            np.random.set_state(state)
        self.assertIs(type(retained), lc_fitter)
        self.assertIs(namespace["lc_fitter"], lc_fitter)
        self.assertIs(namespace["fit_lightcurve"], original)
        self.assertEqual(retained.parameters, expected.parameters)
        self.assertEqual(retained.duration_expected, expected.duration_expected)
        for key in ("time", "data", "model", "transit", "residuals", "transit_upsample", "sdata"):
            self.assertEqual(getattr(retained, key).tobytes(), getattr(expected, key).tobytes())
        self.assertFalse(np.shares_memory(retained.time, trial.time))

    def test_unrelated_fitting_errors_are_not_silently_ignored(self):
        with self.assertRaisesRegex(ValueError,"invalid prior"):
            guarded_lightcurve(Mock(side_effect=ValueError("invalid prior")),Counter())(np.array([1.,2.]))

    def test_native_selection_survives_empty_aperture_and_unusable_first_psf(self):
        calls = []
        def fit(times,*args):
            calls.append(len(times))
            if len(calls)==1:
                return None,None,None
            result=SimpleNamespace(bounds={}, parameters={}, residuals=np.resize([.01,-.01],len(times)),data=np.ones(len(times)),
                                   time=times.copy(),_source_rows=np.arange(len(times)))
            return result,np.ones(len(times)),np.ones(len(times))
        with self.assertRaisesRegex(UnboundLocalError,"res_std"):
            selection_loop(False,fit)()
        calls.clear()
        skipped=Counter()
        result=selection_loop(True,guarded_lightcurve(fit,skipped),empty_comparison=True)()
        self.assertIsNotNone(result['best_fit_lc'])
        self.assertEqual(skipped,{"fewer than two timestamps":1})
        self.assertGreater(len(calls),3)

    def test_valid_candidates_keep_native_ranking_and_no_candidates_fail_clearly(self):
        def fit(times,target,comparison,*args,_source_indices=None):
            score=float(np.mean(comparison))
            result=SimpleNamespace(bounds={},parameters={},residuals=np.resize([score,-score],len(times)),data=np.ones(len(times)),
                                   time=times.copy(),_source_rows=np.arange(len(times)) if _source_indices is None else _source_indices)
            return result,np.ones(len(times)),np.ones(len(times))
        native=selection_loop(False,fit)()
        guarded=selection_loop(True,fit)()
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_ROOT": root}):
            reported = selection_loop(True, reporting_candidates(fit))()
            #replay cli psf and aperture pairs
            self.assertEqual(read_progress(Path(root)), (14, 14))
            with patch.object(Path, "write_text", side_effect=OSError("status storage unavailable")):
                unwritable = selection_loop(True, reporting_candidates(fit))()
        for key in ['comp_star_num','comp_star_coords','min_std','min_aperture','min_annulus']:
            self.assertEqual(native[key],guarded[key])
            self.assertEqual(native[key],reported[key])
            self.assertEqual(native[key],unwritable[key])
        with self.assertRaisesRegex(ValueError,NO_USABLE_FIT):
            selection_loop(True,Mock(return_value=(None,None,None)))()

    def test_entry_guard_and_context_restore_helpers_and_record_skips(self):
        main=next(n for n in ast.parse(SOURCE.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=='main')
        namespace={}
        exec(compile(ast.Module(body=[main],type_ignores=[]),str(SOURCE),'exec'),namespace)
        original_entry=namespace['main']
        entry=guarded_entry(original_entry)
        self.assertIs(entry.__globals__,original_entry.__globals__)
        self.assertIsNot(entry.__code__,original_entry.__code__)
        registration = {"_registration_pair", "_registration_reference", "_register_mosaic", "_measure_apertures"}
        self.assertTrue(registration.issubset(entry.__code__.co_names))
        original=Mock()
        namespace.update(fit_lightcurve=original,log=logging.getLogger(__name__))
        with tempfile.TemporaryDirectory() as root,patch.dict(os.environ,{'EXOPLANET_WORLD_JOB_ROOT':root}):
            with self.assertRaisesRegex(RuntimeError,'stop'):
                with guarded_fitting(namespace):
                    self.assertTrue(registration.issubset(namespace))
                    self.assertEqual(namespace['fit_lightcurve'](np.array([])),(None,None,None))
                    raise RuntimeError('stop')
            audit=json.loads((Path(root)/'fit-trials.json').read_text())
        self.assertEqual(audit['skipped_candidates'],{'fewer than two timestamps':1})
        self.assertIs(namespace['fit_lightcurve'],original)
        self.assertFalse(registration.intersection(namespace))

    def test_audit_io_failure_cannot_replace_the_native_result(self):
        expected=(object(), np.ones(2), np.ones(2))
        original=Mock(return_value=expected)
        namespace=dict(fit_lightcurve=original,log=logging.getLogger(__name__))
        with tempfile.TemporaryDirectory() as root,patch.dict(os.environ,{'EXOPLANET_WORLD_JOB_ROOT':root}), \
                patch.object(Path,'write_text',side_effect=OSError('disk full')), \
                patch.object(Path,'unlink',side_effect=OSError('cleanup unavailable')):
            with guarded_fitting(namespace):
                actual=namespace['fit_lightcurve'](np.array([1.,2.]))
        self.assertIs(actual,expected)
        self.assertIs(namespace['fit_lightcurve'],original)
