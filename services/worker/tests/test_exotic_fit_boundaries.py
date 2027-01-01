from collections import Counter
import logging
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

from app.exotic_diagnostics import final_lightcurve, optional_diagnostics
from app.exotic_fit_rows import capture_fit_rows,align_selected_fit
from app.exotic_fit_validation import CandidateFitError,FitSetupError,guarded_fitter,validate_series,validate_frame_count
from app.exotic_fitting import guarded_lightcurve
from test_exotic_fitting import native_fit


class FitBoundaryTests(unittest.TestCase):
    def test_frame_count_preflight_uses_final_fit_minimum(self):
        with self.assertRaisesRegex(ValueError, "at least 5 retained science frames"):
            validate_frame_count(4)
        validate_frame_count(5)

    def test_exact_native_masks_keep_fluxes_and_centroids_on_the_same_original_rows(self):
        original=native_fit()
        namespace=original.__globals__
        #real filtering with unsorted duplicate times
        times=np.array([4.,2.,2.,3.,1.,5.])+2450000
        target=np.array([100.,110.,120.,-1.,140.,150.])
        comparison=np.full(6,100.)
        clip=np.array([False,False,True,False,False,False])
        namespace['sigma_clip']=Mock(return_value=clip)
        namespace['lc_fitter']=lambda time,data,dataerr,airmass,*args,**kwargs: SimpleNamespace(time=time,data=data,dataerr=dataerr,airmass=airmass)
        parameters=dict(rprs=.1,aRs=6.,pPer=2.,inc=88.,ecc=0.,omega=90.,midT=2450000.,midTUnc=.001,pPerUnc=.00001)
        native=original(times,target,comparison,np.ones(6),[.1]*4,parameters,times.copy())
        rows=np.argsort(times)[~clip]
        rows=rows[target[rows]>0]
        adapted=capture_fit_rows(original)
        candidate=guarded_lightcurve(adapted,Counter())
        source=np.array([10,12,14,16,18,20])
        fit,f1,f2=candidate(times,target,comparison,np.ones(6),[.1]*4,parameters,times.copy(),_source_indices=source)
        np.testing.assert_array_equal(fit.time,native[0].time)
        np.testing.assert_array_equal(fit.data,native[0].data)
        np.testing.assert_array_equal(fit._source_rows,source[rows])
        np.testing.assert_array_equal(f1,target[rows])
        np.testing.assert_array_equal(f2,comparison[rows])
        centroids={name:np.arange(25,dtype=float)+offset for name,offset in [('x_targ',100),('y_targ',200),('x_ref',300),('y_ref',400)]}
        align_selected_fit(fit,centroids,dict(flux_tar=f1,flux_ref=f2,flux_unc_tar=np.sqrt(f1),flux_unc_ref=np.sqrt(f2)))
        np.testing.assert_array_equal(centroids['x_targ'],source[rows]+100)

    def test_candidate_numerical_failure_is_local_but_invalid_shared_priors_stop(self):
        def numerical(*args,**kwargs):
            raise np.linalg.LinAlgError('singular candidate')
        numerical._validated_candidate=True
        skipped=Counter()
        self.assertEqual(guarded_lightcurve(numerical,skipped)(np.arange(10.)),(None,None,None))
        self.assertEqual(sum(skipped.values()),1)
        def invalid(*args,**kwargs):
            raise FitSetupError('invalid period')
        invalid._validated_candidate=True
        with self.assertRaisesRegex(FitSetupError,'invalid period'):
            guarded_lightcurve(invalid,Counter())(np.arange(10.))

    def test_final_inputs_reject_empty_zero_uncertainty_and_nonfinite_measurements(self):
        good=[np.arange(10.),np.ones(10),np.full(10,.01),np.ones(10)]
        for index,value in [(0,np.array([])),(1,np.full(10,np.nan)),(2,np.zeros(10)),(3,np.full(10,np.inf))]:
            values=good.copy();values[index]=value
            with self.subTest(index=index),self.assertRaises(CandidateFitError):
                validate_series(*values)

    def test_valid_factory_arguments_and_results_are_unchanged(self):
        time=np.arange(10.);data=np.ones(10);errors=np.full(10,.01);airmass=np.ones(10)
        result=SimpleNamespace(time=time,data=data,dataerr=errors,airmass=airmass,residuals=np.linspace(-.01,.01,10))
        original=Mock(return_value=result)
        prior={'per':2.,'ars':6.,'rprs':.1,'ecc':0.}
        bounds={'rprs':[0.,.2]}
        actual=guarded_fitter(original)(time,data,errors,airmass,prior,bounds,mode='ns')
        self.assertIs(actual,result)
        self.assertIs(original.call_args.args[0],time)
        self.assertIs(original.call_args.args[4],prior)
        self.assertEqual(original.call_args.kwargs,{'mode':'ns'})
        #zero width bound names missing uncertainty
        with self.assertRaisesRegex(FitSetupError,'no planet-to-star radius ratio uncertainty'):
            guarded_fitter(original)(time,data,errors,airmass,prior,{'rprs':[0.,0.]})
        with self.assertRaisesRegex(FitSetupError,'no mid-transit time uncertainty'):
            guarded_fitter(original)(time,data,errors,airmass,prior,{'tmid':[5.,5.]})
        #exotic reversed range passes through
        reversed_bounds={'tmid':[5.3,4.7]}
        self.assertIs(guarded_fitter(original)(time,data,errors,airmass,prior,reversed_bounds),result)
        self.assertEqual(original.call_args.args[5],{'tmid':[5.3,4.7]})
        #non finite bound reported as missing
        with self.assertRaisesRegex(FitSetupError,'missing or invalid'):
            guarded_fitter(original)(time,data,errors,airmass,prior,{'rprs':[0.,np.inf]})

    def test_final_plot_uses_one_model_and_preserves_export_phases(self):
        from exotic.api.elca import get_phase, lc_fitter
        mid, period = 2460041.95445, .381073
        for start, end in [(-.31, .008), (-.08, .06), (2.68, 3.05), (-.8, .8)]:
            with self.subTest(start=start), tempfile.TemporaryDirectory() as directory:
                fit = lc_fitter.__new__(lc_fitter)
                fit.parameters = dict(tmid=mid, per=period, rprs=.1)
                fit.errors = dict(tmid=.052, rprs=.02)
                fit.time = mid + period * np.linspace(start, end, 311)
                fit.time_upsample = np.linspace(fit.time[0], fit.time[-1], 1000)
                fit.phase = get_phase(fit.time, period, mid)
                fit.phase_upsample = get_phase(fit.time_upsample, period, mid)
                fit.residuals = .01 * np.sin(np.arange(len(fit.time)))
                fit.data = fit.detrended = 1 + fit.residuals
                fit.transit_upsample = np.linspace(1, .99, 1000)
                original = fit.phase.copy(), fit.phase_upsample.copy()
                with patch.object(plt, "close", wraps=plt.close) as close:
                    final_lightcurve(fit, fit.transit_upsample, "K2-22 b", directory, "2023-04-07")
                figure = close.call_args.args[0]
                self.assertFalse(plt.fignum_exists(figure.number))
                light, residuals = figure.axes
                models = [line for line in light.lines if line.get_color() == "r"]
                self.assertEqual(len(models), 1)
                np.testing.assert_array_equal(models[0].get_ydata(), fit.transit_upsample)
                shift = round((start + end) / 2)
                expected = np.linspace(start - shift, end - shift, len(fit.time))
                np.testing.assert_allclose(models[0].get_xdata(), np.linspace(*expected[[0, -1]], 1000), atol=2e-9)
                for panel in (light, residuals):
                    points = next(line for line in panel.lines if line.get_marker() == ".")
                    np.testing.assert_allclose(points.get_xdata(), expected, atol=2e-9)
                np.testing.assert_array_equal(fit.phase, original[0])
                np.testing.assert_array_equal(fit.phase_upsample, original[1])
                for extension in ("png", "pdf"):
                    path = Path(directory) / f"FinalLightCurve_K2-22 b_2023-04-07.{extension}"
                    self.assertGreater(path.stat().st_size, 0)

    def test_optional_plot_failure_keeps_science_running_and_closes_its_figures(self):
        def broken():
            plt.figure()
            raise ValueError('invalid diagnostic coordinates')
        original=plt.figure()
        namespace={'plot_fov':broken,'plot_centroids':Mock(return_value='centroids'),'log':logging.getLogger(__name__)}
        try:
            with self.assertLogs(__name__,level='WARNING'),optional_diagnostics(namespace):
                self.assertIsNone(namespace['plot_fov']())
                self.assertEqual(namespace['plot_centroids'](),'centroids')
            self.assertEqual(plt.get_fignums(),[original.number])
            self.assertIs(namespace['plot_fov'],broken)
        finally:
            plt.close(original)

    def test_storage_errors_and_required_final_plots_are_not_hidden(self):
        required=Mock(side_effect=ValueError('required final curve failed'))
        namespace={'plot_fov':Mock(side_effect=OSError('disk full')),'plot_final_lightcurve':required,'log':logging.getLogger(__name__)}
        with optional_diagnostics(namespace):
            with self.assertRaisesRegex(OSError,'disk full'):
                namespace['plot_fov']()
            self.assertIs(namespace['plot_final_lightcurve'],required)
