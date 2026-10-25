import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from app.exotic_final_plot import model_phases, phase_correct_final_plot, plot_final_lightcurve

# K2-141 b, LCO COJ 0m4a, 2026-09-08: a 2.8 h observation of a 6.7 h orbit that
# starts before EXOTIC's -0.25 phase fold.
PERIOD, TMID = 0.2803244, 2461292.167
TIMES = np.linspace(2461292.07650935, 2461292.19217461, 155)


def model(times):
    # A box transit of K2-141 b's 0.94 h duration, enough to locate the dip.
    return np.where(np.abs(np.asarray(times) - TMID) < 0.0196, 0.99923, 1.0)


class FinalPlotTests(unittest.TestCase):
    def test_model_follows_the_phase_of_each_time_and_breaks_at_the_fold(self):
        grid = np.linspace(TIMES.min(), TIMES.max(), 1000)
        phase, wraps_at = model_phases(grid, PERIOD, TMID)
        self.assertEqual(len(wraps_at), 1)
        self.assertTrue(np.isnan(phase[wraps_at[0]]))
        values = np.insert(model(grid), wraps_at, np.nan)
        dip = phase[values < 1]
        self.assertLess(np.max(np.abs(dip)), 0.075, "The transit is drawn at phase 0")
        finite = phase[np.isfinite(phase)]
        self.assertFalse(np.any((finite > 0.1) & (finite < 0.67)), "Nothing is drawn where there is no data")

    def test_final_plot_draws_the_same_model_without_stretching_it(self):
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        lines = []

        def plot_bestfit():
            figure, axes = plt.subplots(2)
            original = axes[0].plot
            axes[0].plot = lambda x, y, *args, **kwargs: lines.append((np.asarray(x), np.asarray(y))) or original(x, y, *args, **kwargs)
            return figure, axes

        fit = SimpleNamespace(time=TIMES, parameters={"per": PERIOD, "tmid": TMID}, plot_bestfit=plot_bestfit)
        high_res = model(np.linspace(TIMES.min(), TIMES.max(), 1000))
        with tempfile.TemporaryDirectory() as folder:
            plot_final_lightcurve(fit, high_res, "K2-141 b", folder, "2026-09-08")
            self.assertTrue((Path(folder) / "FinalLightCurve_K2-141 b_2026-09-08.png").is_file())
        x, y = lines[-1]
        self.assertEqual(np.count_nonzero(np.isfinite(y)), len(high_res), "Every model value is drawn")
        self.assertLess(np.nanmax(np.abs(x[y < 1])), 0.075)

    def test_observations_inside_the_fold_draw_as_before(self):
        grid = np.linspace(TMID - 0.05, TMID + 0.05, 1000)
        phase, wraps_at = model_phases(grid, PERIOD, TMID)
        self.assertEqual(len(wraps_at), 0)
        np.testing.assert_allclose(phase, np.linspace(phase.min(), phase.max(), 1000), atol=1e-9)

    def test_the_exotic_renderer_is_restored_after_the_run(self):
        def original(*args):
            return None
        namespace = {"plot_final_lightcurve": original}
        with phase_correct_final_plot(namespace):
            self.assertIsNot(namespace["plot_final_lightcurve"], original)
        self.assertIs(namespace["plot_final_lightcurve"], original)


if __name__ == "__main__":
    unittest.main()
