import ast
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from app.quick_look import quick_look, save_preview
from app.runner import _artifacts, archive_reduction_log


def fixture():
    return SimpleNamespace(time=np.array([2459000.1, 2459000., 2459000.05]),
        detrended=np.array([1., 1.01, .98]), detrendederr=np.full(3, .002),
        time_upsample=np.linspace(2459000, 2459000.1, 10), transit_upsample=np.ones(10))


class QuickLookTests(unittest.TestCase):
    def test_native_selected_fit_is_published_before_clipping_without_mutation(self):
        # Execute the actual pinned CLI selection announcement in its native
        # caller frame; a future engine change must update this contract.
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        main = next(n for n in ast.parse(source.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == "main")
        branch = next(n for n in ast.walk(main) if isinstance(n, ast.If)
                      and "Best Comparison Star:" in ast.unparse(n)
                      and ast.unparse(n.test) == "photometry_info['min_aperture'] == 0")
        native = ast.unparse(branch)
        marker = source.read_text().index('log_info(f"Best Comparison Star:')
        self.assertLess(marker, source.read_text().index("best_fit_lc.time ="))
        self.assertGreater(marker, source.read_text().index("photometry_info.update(best_fit_lc=copy.deepcopy(myfit)", source.read_text().index("photometry_info =")))
        for aperture in (0, -3, 3):
            with self.subTest(aperture=aperture), tempfile.TemporaryDirectory() as directory:
                fit = fixture()
                before = deepcopy(fit.__dict__)
                logger = Mock()
                scope = {"log_info": logger, "np": np}
                exec("def entry(photometry_info):\n" + "\n".join("    " + line for line in native.splitlines()), scope)
                original = scope["log_info"]
                with patch.dict("os.environ", {"EXORELAY_JOB_ROOT": directory}), quick_look(scope, scope["entry"]):
                    scope["entry"]({"best_fit_lc": fit, "comp_star_num": 2,
                                    "min_aperture": aperture, "min_annulus": 9, "min_std": .01})
                self.assertIs(scope["log_info"], original)
                data = json.loads((Path(directory) / "quick-look.json").read_text())
                np.testing.assert_allclose([p[0] for p in data["points"]], [0, 1.2, 2.4])
                self.assertEqual([p[1] for p in data["points"]], [1.01, .98, 1.])
                for key, value in before.items():
                    np.testing.assert_array_equal(getattr(fit, key), value)
                self.assertGreater(logger.call_count, 1)

    def test_real_native_least_squares_fit_can_be_read_without_refitting(self):
        from exotic.api.elca import lc_fitter, transit
        prior = dict(rprs=.1, ars=9., per=3., inc=89., u0=.4, u1=.1, u2=.1, u3=-.1,
                     ecc=0., omega=90., tmid=2459000., a1=1., a2=0.)
        times = np.linspace(prior["tmid"] - .12, prior["tmid"] + .12, 100)
        flux = transit(times, prior) + .0005 * np.sin(np.arange(100))
        fit = lc_fitter(times, flux, np.full(100, .001), np.ones(100), prior,
                        {"rprs": [.05, .15], "a1": [.99, 1.01]}, mode="lm")
        saved = deepcopy(fit.__dict__)
        with tempfile.TemporaryDirectory() as directory:
            save_preview(Path(directory), fit)
            data = json.loads((Path(directory) / "quick-look.json").read_text())
        self.assertEqual(len(data["points"]), 100)
        self.assertEqual(len(data["model"]), 1000)
        np.testing.assert_array_equal(np.array(data["points"])[:, 1], fit.detrended)
        np.testing.assert_array_equal(np.array(data["model"])[:, 1], fit.transit_upsample)
        for key, value in saved.items():
            if isinstance(value, np.ndarray):
                np.testing.assert_array_equal(getattr(fit, key), value)
        self.assertEqual(saved["parameters"], fit.parameters)

    def test_bad_or_unwritable_preview_does_not_interrupt_native_execution(self):
        scope = {"log_info": Mock()}
        exec('def entry(photometry_info):\n    log_info("Best Comparison Star: #1")\n    return "posterior still runs"', scope)
        for error in [ValueError("bad data"), OSError("read only")]:
            with patch.dict("os.environ", {"EXORELAY_JOB_ROOT": "/unused"}), patch("app.quick_look.save_preview", side_effect=error) as save:
                with quick_look(scope, scope["entry"]):
                    self.assertEqual(scope["entry"]({"best_fit_lc": fixture()}), "posterior still runs")
                save.assert_called_once()

    def test_only_selected_fit_and_only_once(self):
        scope = {"log_info": Mock()}
        exec('def entry(photometry_info):\n    log_info("Best Comparison Star: None")\n    log_info("Best Comparison Star: None")', scope)
        with patch.dict("os.environ", {"EXORELAY_JOB_ROOT": "/unused"}), patch("app.quick_look.save_preview") as save:
            with quick_look(scope, scope["entry"]):
                scope["log_info"]("Best Comparison Star: #9")
                save.assert_not_called()
                scope["entry"]({"best_fit_lc": fixture()})
            save.assert_called_once()

    def test_invalid_arrays_do_not_publish_partial_json(self):
        for name, value in [("time", np.array([1., 1., 1.])), ("time", np.array([1., 2.])),
                            ("detrended", np.full(3, np.nan)), ("transit_upsample", np.full(10, np.inf))]:
            with tempfile.TemporaryDirectory() as directory:
                fit = fixture(); setattr(fit, name, value)
                with self.assertRaises(ValueError):
                    save_preview(Path(directory), fit)
                self.assertFalse(list(Path(directory).iterdir()))

    def test_preview_is_not_a_result_and_previous_attempt_is_cleared_even_without_log(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            save_preview(root, fixture())
            (root / "quick-look.json.tmp").write_text("partial")
            (root / "fit-trials.json").write_text('{"version":1}')
            (root / "fit-trials.json.tmp").write_text("partial")
            self.assertEqual(_artifacts(root), [])
            archive_reduction_log(root)
            self.assertFalse((root / "quick-look.json").exists())
            self.assertFalse((root / "quick-look.json.tmp").exists())
            self.assertEqual(len(list((root / "previous-attempts").rglob("quick-look.json"))), 1)
            self.assertFalse((root / "fit-trials.json").exists())
            self.assertFalse((root / "fit-trials.json.tmp").exists())
            self.assertEqual(len(list((root / "previous-attempts").rglob("fit-trials.json"))), 1)
            self.assertEqual(_artifacts(root), [])


if __name__ == "__main__":
    unittest.main()
