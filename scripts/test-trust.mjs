//run after building browser assets
import path from "node:path";
import { loadRuntime } from "../services/worker/app/exotic_runtime.mjs";

const { python } = await loadRuntime(path.resolve(process.argv[2] ?? "public/browser"),
  path.resolve(".browser-build/bytecode-runtime"), undefined, { bytecodeCache: false });
python.runPython(`
import runpy
from unittest.mock import patch
import numpy as np
from browser_support import initialize, install_host_transport
initialize()
def offline(request):
    raise AssertionError("Unexpected reference request: " + request)
install_host_transport(offline)
cli = runpy.run_module("exotic.exotic", run_name="exotic.exotic")["main"].__globals__
from app import exotic_trust as trust, exotic_trust_data
from app.exotic_centroids import guarded_centroid
from app.exotic_fit_rows import capture_fit_rows
from app.exotic_fitting import guarded_fitting
from app.exotic_transit_cache import cached_transit_models
from scipy.optimize._lsq.common import solve_lsq_trust_region as standard
from scipy.optimize._lsq.trf import trf

rng = np.random.default_rng(10248)
kernel = trust.trust_kernel()
with_fallback = trust.checked_step(standard, kernel)
checked = 0
for i in range(20000):
    n = 5 if i % 2 else 7
    uf = rng.normal(0., 10. ** rng.uniform(-12., 8.), n)
    s = np.sort(10. ** rng.uniform(-21., 17., n))[::-1]
    if i % 3 == 0:
        s = np.sort(rng.random(n))[::-1]
    if i % 5 == 0:
        s[-1] = 0.
    args = (n, int(rng.integers(n, 4500)), uf, s, rng.normal(size=(n, n)),
            np.float64(10. ** rng.uniform(-9., 10.)), np.float64(10. ** rng.uniform(-12., 12.)) if i % 3 else 0.)
    before = [v.tobytes() for v in args[2:5]]
    actual = kernel(*args)
    assert before == [v.tobytes() for v in args[2:5]]
    if actual is not None:
        assert trust._matches(actual, standard(*args)), i
        checked += 1
    else:
        with np.errstate(all="ignore"):
            assert trust._matches(with_fallback(*args), standard(*args)), i
assert checked > 19500
for bad in [np.inf, -np.inf, np.nan]:
    assert kernel(n, 999, uf, np.full(n, bad), np.eye(n), 1., .01) is None

for replacement in [lambda *args: None, lambda *args: (np.zeros(5), 0., 0)]:
    trust.accelerated_trf.cache_clear()
    with patch.object(trust, "trust_kernel", return_value=replacement):
        assert trust.accelerated_trf(trf) is trf
trust.accelerated_trf.cache_clear()
with patch.object(exotic_trust_data, "WASM_SHA256", "0" * 64):
    assert trust.accelerated_trf(trf) is trf
trust.accelerated_trf.cache_clear()

counts, errors = {5: 0, 7: 0}, []
def observed(*args):
    step = kernel(*args)
    if step is not None:
        counts[args[0]] += 1
        if not trust._matches(step, standard(*args)):
            errors.append(args[0])
    return step
with patch.object(trust, "trust_kernel", return_value=observed):
    assert trust.accelerated_trf(trf) is not trf
status = cli["plateStatus"]
status.initializeFilenames(["000001.fits"])
status.setCurrentFilename("000001.fits")
original = cli["fit_centroid"]
fast = guarded_centroid(original, cli["mesh_box"], status)
yy, xx = np.mgrid[:66, :62]
for i in range(12):
    image = cli["gaussian_psf"](xx, yy, 33.23, 34.67, 3020., 2.2, 1.4, .18, 345.)
    image += rng.normal(0., 3., image.shape)
    args = image, [33., 35.], 0
    assert fast(*args).tobytes() == original(*args).tobytes()

params = dict(midT=2460717.074, pPer=1.354, midTUnc=.0003, pPerUnc=.000001,
              rprs=.13, aRs=5.5, inc=87., ecc=.12, omega=26.)
ld = [.45, -.1, .35, -.08]
times = params["midT"] + np.linspace(-.06, .08, 77)
am = 1.15 + np.linspace(-.2, .7, len(times)) ** 2
shape = cli["transit"](times, dict(tmid=params["midT"], per=1.354, rprs=.13, ars=5.5,
                                  inc=87., ecc=.12, omega=26., u0=ld[0], u1=ld[1], u2=ld[2], u3=ld[3]))
raw = capture_fit_rows(cli["fit_lightcurve"])
for comparison in [np.ones(len(times)), 1.e5 * (1. + rng.normal(0., .002, len(times)))]:
    target = shape * 1.e5 * np.exp(-.02 * am) * (1. + rng.normal(0., .002, len(times)))
    args = times, target, comparison, am, ld, params, times
    np.random.seed(12)
    baseline, f1, f2 = raw(*args)
    np.random.seed(12)
    with guarded_fitting(cli), cached_transit_models():
        candidate, u1, u2 = cli["fit_lightcurve"](*args)
    assert candidate.parameters == baseline.parameters and candidate.prior == baseline.prior
    for a, b in [(u1, f1), (u2, f2), (candidate.model, baseline.model), (candidate.residuals, baseline.residuals)]:
        assert a.tobytes() == b.tobytes()
assert min(counts.values()) > 10 and not errors
print(f"Verified {checked} synthetic trust-region solutions plus every supported step in complete fits {counts}.")
`);
