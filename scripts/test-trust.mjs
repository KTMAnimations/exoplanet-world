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
from scipy.optimize._lsq.trf import select_step, trf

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

def compare_selection(*args):
    p, ph = args[4:6]
    before = p.tobytes(), ph.tobytes()
    picked = kernel.choose(*args)
    assert before == (p.tobytes(), ph.tobytes())
    if picked is not None:
        trial = p.copy(), ph.copy()
        baseline = p.copy(), ph.copy()
        actual = trust._selected_arrays(*picked, *trial)
        expected = select_step(*args[:4], *baseline, *args[6:])
        assert trust._same_selection(actual, expected, trial, baseline)
    return picked

def check_selections():
    probe = np.random.default_rng(108147)
    seen = {5: np.zeros(4, int), 7: np.zeros(4, int)}
    assert kernel.choose is not None
    for i in range(6000):
        n = 5 if i % 2 else 7
        m = (n, n+1, 37, 87, 256, 77, 197, 961, 110, 42, 982, 1024, 31, 21, 100)[(i//2) % 15]
        x = probe.normal(size=n)
        if i % 7 == 0:
            x[-1] = 2460574.001
        lo = x - 10. ** probe.uniform(-4., 2., n)
        hi = x + 10. ** probe.uniform(-4., 2., n)
        radius = np.float64(10. ** probe.uniform(-5., 5.))
        ph = probe.normal(size=n)
        theta = max(.995, 1.-probe.random()*.01)
        if i % 6 == 0:
            ph[1] = 0.
        ph *= radius * probe.random() / np.linalg.norm(ph)
        d = 10. ** probe.uniform(-4., 3., n)
        p = d * ph
        J = probe.normal(size=(m, n)) * 10. ** probe.uniform(-6., 5., n)
        g = probe.normal(size=n) * 10. ** probe.uniform(-8., 6., n)
        diag = probe.random(n) * 10. ** probe.uniform(-8., 6., n)
        if i % 11 == 0:
            p[-1] = -0.
        if i % 13 == 0:
            g[:] = 0.
        if i % 17 == 0:
            ph[2] = p[2] = -0.
        if i % 19 == 0:
            theta = 1.
        if i % 23 == 0:
            lo, hi = x - 1., x + 1.
            ph[:2] = p[:2] = .4 * radius
            d[:2] = 1.
        if i % 27 == 0:
            ph[:] = p[:] = 0.
        #real candidate bounds are strided columns
        lo, hi = np.stack((lo, hi), axis=1).T
        chosen = compare_selection(x, J, diag, g, p, ph, d, radius, lo, hi, theta)
        if chosen is not None:
            seen[n][chosen[0]] += 1
    assert all(counts.min() > 10 and counts.sum() > 2600 for counts in seen.values())
    for bad in (0., np.inf, np.nan, 1e280):
        assert kernel.choose(x, J, diag, g, p, ph, d, bad, lo, hi, theta) is None
    for bad in (np.inf, -np.inf, np.nan):
        assert kernel.choose(x, J, np.full(n, bad), g, p, ph, d, radius, lo, hi, theta) is None
    print(f"Verified each reflected step, predicted reduction and input mutation {seen}.")

check_selections()
with patch.object(trust, "_selection", side_effect=MemoryError):
    assert trust.trust_kernel().choose is None

for replacement in [lambda *args: None, lambda *args: (np.zeros(5), 0., 0)]:
    trust.accelerated_trf.cache_clear()
    with patch.object(trust, "trust_kernel", return_value=replacement):
        assert trust.accelerated_trf(trf) is trf
trust.accelerated_trf.cache_clear()
with patch.object(exotic_trust_data, "WASM_SHA256", "0" * 64):
    assert trust.accelerated_trf(trf) is trf
trust.accelerated_trf.cache_clear()

counts, selections, errors = {5: 0, 7: 0}, {5: 0, 7: 0}, []
def observed(*args):
    step = kernel(*args)
    if step is not None:
        counts[args[0]] += 1
        if not trust._matches(step, standard(*args)):
            errors.append(args[0])
    return step
def check_actual(*args):
    try:
        picked = compare_selection(*args)
    except Exception as error:
        errors.append(str(error))
        return None
    if picked is not None:
        selections[len(args[0])] += 1
    return picked
observed.choose = check_actual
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
assert min(counts.values()) > 10 and min(selections.values()) > 10 and not errors
print(f"Verified {checked} synthetic trust-region solutions plus every supported step in complete fits {counts}.")
`);
