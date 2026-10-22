import copy
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from exotic.api import elca

from app.exotic_sampling import (
    MAX_NCALLS, SAMPLER_SEED, SamplingSetupError, fit_input_digest,
    reproducible_sampling, require_sampler,
)


def fixture():
    prior = dict(rprs=.1, per=3., ars=12., ecc=0., inc=88.5, omega=90., tmid=2460641.5,
                 u0=.4, u1=.2, u2=.1, u3=.05, a1=1., a2=0.)
    times = np.linspace(prior['tmid']-.08, prior['tmid']+.08, 60)
    flux = elca.transit(times, prior) + np.sin(np.arange(len(times)))*2e-5
    return times, flux, np.full(len(times), .0002), np.ones(len(times)), prior, {
        'rprs': [.07, .13], 'tmid': [prior['tmid']-.005, prior['tmid']+.005]}


class SamplingTests(unittest.TestCase):
    def test_missing_or_different_sampler_is_rejected(self):
        import ultranest
        with patch.object(ultranest, '__version__', 'different'):
            with self.assertRaisesRegex(SamplingSetupError, 'UltraNest 3.6.5'):
                require_sampler()
        with patch.object(elca, 'ReactiveNestedSampler', None):
            with self.assertRaisesRegex(SamplingSetupError, 'did not load'):
                require_sampler()

    def test_shared_fit_matches_unmodified_ultranest_and_restores_rng_and_method(self):
        arguments = fixture()
        numpy_state, python_state = np.random.get_state(), random.getstate()
        original = elca.lc_fitter.fit_nested
        try:
            np.random.seed(SAMPLER_SEED)
            random.seed(SAMPLER_SEED)
            expected = elca.lc_fitter(*copy.deepcopy(arguments), mode='ns', verbose=False)
            np.random.seed(831)
            random.seed(37)
            before_numpy, before_python = np.random.get_state(), random.getstate()
            with tempfile.TemporaryDirectory() as directory:
                with reproducible_sampling(directory):
                    actual = elca.lc_fitter(*copy.deepcopy(arguments), mode='ns', verbose=False)
                provenance = json.loads((Path(directory)/'sampling-protocol.json').read_text())
            self.assertEqual(actual.ns_type, 'ultranest')
            self.assertEqual(actual.parameters, expected.parameters)
            self.assertEqual(actual.errors, expected.errors)
            self.assertEqual(actual.quantiles, expected.quantiles)
            np.testing.assert_array_equal(actual.results['weighted_samples']['points'],
                                          expected.results['weighted_samples']['points'])
            self.assertEqual(provenance['max_ncalls'], MAX_NCALLS)
            self.assertEqual(provenance['seed'], SAMPLER_SEED)
            self.assertEqual(provenance['fits'][0]['state'], 'succeeded')
            self.assertEqual(provenance['fits'][0]['parameters'], ['rprs', 'tmid'])
            self.assertEqual(np.random.get_state()[0], before_numpy[0])
            np.testing.assert_array_equal(np.random.get_state()[1], before_numpy[1])
            self.assertEqual(np.random.get_state()[2:], before_numpy[2:])
            self.assertEqual(random.getstate(), before_python)
            self.assertIs(elca.lc_fitter.fit_nested, original)
        finally:
            np.random.set_state(numpy_state)
            random.setstate(python_state)

    def test_exception_restores_rng_and_method_and_does_not_mark_success(self):
        def broken(fit):
            np.random.uniform(size=50)
            random.random()
            raise RuntimeError('interrupted')
        original = elca.lc_fitter.fit_nested
        numpy_state, python_state = np.random.get_state(), random.getstate()
        with patch.object(elca.lc_fitter, 'fit_nested', broken), tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, 'interrupted'), reproducible_sampling(directory):
                elca.lc_fitter(*fixture(), mode='ns', verbose=False)
            self.assertIs(elca.lc_fitter.fit_nested, broken)
            provenance = json.loads((Path(directory)/'sampling-protocol.json').read_text())
            self.assertEqual(provenance['fits'][0]['state'], 'failed')
        np.testing.assert_array_equal(np.random.get_state()[1], numpy_state[1])
        self.assertEqual(np.random.get_state()[2:], numpy_state[2:])
        self.assertEqual(random.getstate(), python_state)
        self.assertIs(elca.lc_fitter.fit_nested, original)

    def test_changed_budget_and_a_fallback_are_rejected(self):
        fit = elca.lc_fitter(*fixture(), mode='none')
        fit.max_ncalls = 100
        with reproducible_sampling(), self.assertRaisesRegex(SamplingSetupError, 'sampling budget'):
            fit.fit_nested()
        def fallback(fit):
            fit.ns_type = 'dynesty'
        with patch.object(elca.lc_fitter, 'fit_nested', fallback):
            with reproducible_sampling(), self.assertRaisesRegex(SamplingSetupError, 'different scientific sampler'):
                elca.lc_fitter(*fixture(), mode='ns')

    def test_input_digest_includes_measurements_priors_and_parameter_order(self):
        fit = elca.lc_fitter(*fixture(), mode='none')
        digest = fit_input_digest(fit)
        changed = copy.deepcopy(fit)
        changed.data[0] += .000001
        self.assertNotEqual(fit_input_digest(changed), digest)
        changed = copy.deepcopy(fit)
        changed.prior['inc'] += .1
        self.assertNotEqual(fit_input_digest(changed), digest)
        changed = copy.deepcopy(fit)
        changed.bounds = dict(reversed(list(changed.bounds.items())))
        self.assertNotEqual(fit_input_digest(changed), digest)


if __name__ == '__main__':
    unittest.main()
