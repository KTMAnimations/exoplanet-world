//run after building browser assets
import path from "node:path";
import { loadRuntime } from "../services/worker/app/exotic_runtime.mjs";

const { python } = await loadRuntime(path.resolve(process.argv[2] ?? "public/browser"),
  path.resolve(".browser-build/bytecode-runtime"), undefined, { bytecodeCache: false });
python.runPython(`
import logging
import os
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from browser_support import initialize
initialize()
os.environ["SOURCE_DATE_EPOCH"] = "1700000000"
from matplotlib import pyplot as plt
from app import exotic_diagnostics as diagnostics
from exotic import version
cli = runpy.run_module("exotic.exotic", run_name="exotic.exotic")["main"].__globals__
plot = cli["plot_obs_stats"]

time = np.linspace(2455500.5, 2455500.68, 71)
fit = SimpleNamespace(time=time, airmass=1.03 + 0.2 * (time - time[0]))
samples = np.random.default_rng(2).normal(size=(time.size, 7))
samples[:, 0] += 1200
samples[:, 2] *= 10000
samples[:, 3] = 2.5
samples[1:4, 4] = np.nan
psf = {"target": samples, "comp1": np.full_like(samples, 11.0)}
namespace = {"plot_obs_stats": plot, "log": logging.getLogger("test")}
def render(label):
    out = Path("/tmp") / label
    (out / "temp").mkdir(parents=True)
    namespace["plot_obs_stats"](fit, [[1, 2]], psf, np.arange(time.size), np.ones(time.size, bool),
                                "Test", str(out), "2025-01-02")
    return {p.name: p.read_bytes() for p in (out / "temp").glob("*")}

before = set(plt.get_fignums())
expected = render("original")
assert len(expected) == 4
with patch.object(diagnostics, "_StaticTicks", wraps=diagnostics._StaticTicks) as cache:
    with diagnostics.optional_diagnostics(namespace):
        assert render("optimized") == expected
        assert cache.call_count == 24, (plot.__module__, plot.__code__.co_filename, cache.call_count)
        with patch.object(version, "__version__", "unsupported"):
            assert render("fallback") == expected
        assert cache.call_count == 24
        interrupted = []
        def fail():
            interrupted.extend(axis for panel in plt.gcf().axes for axis in (panel.xaxis, panel.yaxis))
            raise OSError("interrupted layout")
        with patch.object(plt, "tight_layout", fail):
            try:
                render("interrupted")
                raise AssertionError("storage failure was hidden")
            except OSError:
                pass
        assert len(interrupted) == 12
        assert all("_update_ticks" not in vars(axis) and "_get_tick_bboxes" not in vars(axis) for axis in interrupted)
assert namespace["plot_obs_stats"] is plot
assert set(plt.get_fignums()) == before
print("EXOTIC statistical PNG and PDF files, fallback and figure cleanup match")
`);
