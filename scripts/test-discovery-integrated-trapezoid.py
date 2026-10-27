import unittest
import numpy as np
from leo_vetter.models import TrapezoidModel
from discovery_integrated_trapezoid import integrated


class IntegrationTests(unittest.TestCase):
    def test_against_dense_midpoint_quadrature_at_edges_and_wrap(self):
        for qin in (0., .0038, .2, .5):
            model = TrapezoidModel(2., 0., .02, .1, qin, 1.)
            times = np.array([-.999, -.105, -.1, -.099, -.05, 0., .05, .099, .1, .105, .999])
            offsets = (np.arange(20000) + .5) / 20000 * .02 - .01
            samples = times[:, None] + offsets
            if qin == 0:
                phase = (samples / 2 + .5) % 1 - .5
                expected = (1 - .02 * (abs(phase) <= .05)).mean(axis=1)
            else:
                expected = model.model(model.params, samples.ravel()).reshape(samples.shape).mean(axis=1)
            np.testing.assert_allclose(integrated(model.params, times, .02), expected, atol=2e-8, rtol=0)

    def test_periodic_and_zero_duration_limits(self):
        model = TrapezoidModel(2., 0., .02, .1, .2, 1.)
        t = np.linspace(-1, 1, 103)
        np.testing.assert_allclose(integrated(model.params, t, .02), integrated(model.params, t+4, .02), atol=1e-14)
        model.params['qtran'].value = 0
        np.testing.assert_array_equal(integrated(model.params, t, .02), np.ones(len(t)))


if __name__ == '__main__':
    unittest.main()
