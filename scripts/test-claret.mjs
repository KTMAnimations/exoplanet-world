//run after building browser assets
import path from "node:path";
import { loadRuntime } from "../services/worker/app/exotic_runtime.mjs";

const { python } = await loadRuntime(path.resolve(process.argv[2] ?? "public/browser"),
  path.resolve(".browser-build/bytecode-runtime"), undefined, { bytecodeCache: false });
python.runPython(`
import copy, runpy
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from browser_support import initialize, install_host_transport

initialize()
def offline(request):
    raise AssertionError("Unexpected reference request: " + request)
install_host_transport(offline)
cli = runpy.run_module("exotic.exotic", run_name="exotic.exotic")["main"].__globals__
from app import exotic_claret, exotic_claret_data
from app.exotic_candidates import candidate_fitter
from app.exotic_fit_rows import capture_fit_rows
from app.exotic_fitting import guarded_fitting
from app.exotic_transit_cache import cached_transit_models
from exotic.api import elca
from pylightcurve.models.exoplanet_lc import transit as pytransit, transit_flux_drop
from scipy.optimize import _numdiff
`);
const validation = WebAssembly.validate;
try {
  WebAssembly.validate = () => false;
  python.runPython("legacy = exotic_claret.claret_kernel()\nassert not legacy.simd");
} finally {
  WebAssembly.validate = validation;
}
python.runPython(`
with patch.object(exotic_claret, "_matching_angles", return_value=False):
    assert not exotic_claret.claret_kernel().simd
with patch.object(exotic_claret_data, "SIMD_SHA256", "0" * 64):
    assert not exotic_claret.claret_kernel().simd
with patch.object(exotic_claret, "_simd_kernel", side_effect=RuntimeError("unavailable")):
    assert not exotic_claret.claret_kernel().simd

def validate_clipping():
    import ast, warnings
    from pathlib import Path
    from app import exotic_candidates as candidates
    assert candidates._quiet_arithmetic()
    original = cli["sigma_clip"]
    source = Path(original.__code__.co_filename).read_text()
    fast = candidates.candidate_clip(ast.parse(source), original)
    assert fast.__globals__["_bootstrap_widths"] is candidates._bootstrap_widths
    probe = np.random.default_rng(9307)

    def clipped(run, data, seed, dt):
        np.random.seed(seed)
        with warnings.catch_warnings(record=True) as records:
            warnings.simplefilter("always")
            mask = run(data, dt=dt)
        messages = [(w.category, str(w.message), w.filename, w.lineno) for w in records]
        return mask.tobytes(), np.random.bytes(4096), messages

    checked = 0
    for i in range(96):
        n = int(probe.integers(41, 300))
        res = probe.normal(0., .002, n)
        res[0], res[-1], res[7] = np.inf, -np.inf, np.nan
        res[13::17] = np.nan
        np.random.seed(i)
        expected = np.array([np.nanstd(np.random.choice(res, 25)) for _ in range(100)])
        rng_after = np.random.bytes(4096)
        np.random.seed(i)
        widths = candidates._bootstrap_widths(res)
        assert widths is not None and widths.tobytes() == expected.tobytes()
        assert np.random.bytes(4096) == rng_after
        series = 1. + probe.normal(0., .001, n)
        series[i % n] = np.inf if i % 2 else -np.inf
        if i % 4 == 0:
            series[n // 2] = -np.inf
        if i % 9 == 0:
            series[:] = np.inf
        dt = 9 if i % 3 else 41
        assert clipped(fast, series, i, dt) == clipped(original, series, i, dt), i
        checked += 1
    print(f"Verified all {100 * checked} bootstrap widths, clipping masks, warnings and random draws.")
validate_clipping()

def validate_steps():
    eps = float(_numdiff._eps_for_method(np.dtype(float), np.dtype(float), "3-point"))
    cases = np.random.default_rng(17)
    captures = 0
    def collect(fun, x, f, h, side, method):
        return h.tobytes(), side.tobytes()
    def record(*args):
        nonlocal captures
        captures += 1
        return collect(*args)
    reference = exotic_claret.with_globals(_numdiff.approx_derivative, _dense_difference=collect)
    actual = exotic_claret.bounded_derivative(reference, record)
    for n in (5, 7):
        for i in range(1500):
            x = cases.uniform(-5000., 5000., n)
            x[:3] = -0., 0., 2460717.074
            distance = eps * np.maximum(1., np.abs(x))
            widths = cases.choice([0., .125, .5, .9, 1., 1.5, 2., 12.], size=(2, n)) * distance
            widths[0, np.sum(widths, axis=0) == 0.] = 1.
            lower, upper = x - widths[0], x + widths[1]
            if i % 7 == 0:
                lower[1], upper[1] = -np.finfo(float).tiny, np.finfo(float).tiny
            if i % 11 == 0:
                lower[2], upper[2] = np.nextafter(x[2], -np.inf), np.nextafter(x[2], np.inf)
            if i % 13 == 0:
                lower[3] = np.nextafter(x[3] - distance[3], x[3])
                upper[3] = np.nextafter(x[3] + distance[3], np.inf)
            bounds = [lower, upper] if i % 2 else [lower.tolist(), upper.tolist()]
            options = dict(f0=np.ones(77), bounds=bounds, method="3-point", rel_step=None, sparsity=None,
                           args=(), kwargs={})
            assert actual(None, x, **options) == reference(None, x, **options)
    assert captures == 3000
    for unexpected in (np.nan, -np.inf, np.inf):
        broken = x.copy()
        broken[-1] = unexpected
        assert exotic_claret._bounded_steps(broken, bounds, eps) is None
        options["f0"][-1] = unexpected
        assert actual(None, x, **options) == reference(None, x, **options)
    options["f0"][-1] = 1.
    for change in (dict(rel_step=1.e-6), dict(method="2-point"), dict(bounds=[-np.inf, np.inf])):
        altered = dict(options, **change)
        assert actual(None, x, **altered) == reference(None, x, **altered)
    assert captures == 3000
    with patch.object(exotic_claret, "_bounded_steps", return_value=(np.zeros(7), np.ones(7, bool))):
        unchecked = exotic_claret.bounded_derivative(reference, record)
        assert unchecked(None, x, **options) == reference(None, x, **options)
    assert unchecked(None, x, **options) == reference(None, x, **options)
    assert captures == 3000
    print("Verified all 3,000 bounded finite-difference steps and scalar fallback.")
validate_steps()

match = exotic_claret._matching_angles
def verify_angles(exports, sample):
    assert match(exports, sample)
    probe = np.random.default_rng(392)
    for _ in range(256):
        assert match(exports, probe.uniform(.5, 1., 4096))
    return True

with patch.object(exotic_claret, "_matching_angles", verify_angles):
    kernel = exotic_claret.claret_kernel()
assert kernel.simd
print("Verified 1,048,576 paired inverse cosines against scalar interpreter math and tested scalar fallback.")
rng = np.random.default_rng(203)
u = [.45, -.1, .35, -.08]
for p in [.0001, .13, .49999]:
    # Single-column NumPy sums have a different evaluation order.
    assert kernel(u, p, np.array([.51, 3.])) is None
    assert kernel(u, p, np.array([np.nan, 1.])) is None
    #straddle both inverse cosine paths
    switch = 2 * p / np.sqrt(3.)
    z = np.concatenate([p * np.linspace(1., 1.4, 401),
                        [np.nextafter(switch, 0.), switch, np.nextafter(switch, np.inf)]])
    expected = transit_flux_drop(u, p, z)
    assert kernel(u, p, z).tobytes() == legacy(u, p, z).tobytes() == expected.tobytes()
assert kernel(u, .6, np.array([.21, .7])) is None
for i in range(1000):
    p = np.float64(rng.uniform(.0001, .49999))
    z = rng.uniform(0., 1.6, rng.integers(30, 540))
    if i % 2 == 0:
        edges = np.array([0., p, 1-p, 1., np.sqrt(1+p*p), 1+p])
        z[:18] = np.concatenate([edges, np.nextafter(edges, np.inf), np.nextafter(edges, 0)])
    ld = rng.uniform(-.5, .5, 4).tolist()
    before = z.tobytes()
    expected = transit_flux_drop(ld, p, z)
    actual = kernel(ld, p, z)
    assert actual is not None and actual.tobytes() == expected.tobytes(), (i, p)
    assert legacy(ld, p, z).tobytes() == actual.tobytes()
    assert z.tobytes() == before

probe = np.random.default_rng(91)
verified = 0
for i in range(1000):
    p = np.float64(probe.uniform(.0001, .49999))
    period, ars = probe.uniform(.25, 42., 2)
    ecc = 0. if i % 3 == 0 else probe.uniform(1e-8, .85)
    orbit = period, ars, ecc, probe.uniform(80., 90.), probe.uniform(-360., 720.), 2460821.5001
    span = .12 if i % 2 else 20.
    t = orbit[-1] + period * probe.uniform(-span, span, probe.integers(30, 540))
    ld = probe.uniform(-.5, .5, 4).tolist()
    before = t.tobytes()
    expected = pytransit(ld, p, *orbit, t)
    actual = kernel(ld, p, t, orbit)
    reference = legacy(ld, p, t, orbit)
    assert (actual is None) == (reference is None)
    assert t.tobytes() == before
    if actual is not None:
        assert actual.tobytes() == reference.tobytes() == expected.tobytes(), (i, p, orbit)
        verified += 1
assert verified > 900

names = ("rprs", "tmid", "inc", "a1", "a2")
checked = 0
long_cases = [(3000, 0., 89.1, -0.), (3158, .21, 85., -.16), (4096, 0., 70., .17)]
for i in range(350 + len(long_cases)):
    n = probe.integers(6, 382)
    t = 2460717.074 + probe.uniform(-.13, .12, n)
    x0 = np.array([probe.uniform(.001, .46), 2460717.074, probe.uniform(72., 90.),
                   probe.uniform(.15, 200.), probe.uniform(-1., 1.)])
    prior = dict(per=probe.uniform(.9, 4.2), ars=probe.uniform(3., 14.), omega=probe.uniform(-360., 720.),
                 ecc=0. if i % 3 == 0 else probe.uniform(1e-8, .84), u0=.34, u1=.07, u2=-.32, u3=.29)
    if i >= 350:
        #exercise scratch growth and repeated exponentials
        n, ecc, inc, a2 = long_cases[i - 350]
        x0 = np.array([.13, 2460717.074, inc, 1.12, a2])
        prior.update(per=2.57, ars=8.4, ecc=ecc, omega=90.)
        t = x0[1] + np.linspace(-.115, .09, n)
    elif i >= 250:
        t = x0[1] + prior["per"] * probe.uniform(-3., 3., n)
        if i % 3 == 0:
            x0[2] = probe.uniform(0., 1.e-5)
    prior.update(zip(names, x0))
    sample = SimpleNamespace(prior=prior, bounds=dict.fromkeys(names), time=t, airmass=probe.uniform(1., 2., n),
                             data=probe.uniform(.8, 1.2, n), dataerr=probe.uniform(.001, .005, n))
    def residual(x):
        values = dict(prior, **dict(zip(names, x)))
        model = elca.transit(t, values)
        model *= values["a1"] * np.exp(values["a2"] * sample.airmass)
        return ((sample.data - model) / sample.dataerr) ** 2

    h = probe.uniform(1.e-6, .00002, 5) * probe.choice([-1., 1.], size=5)
    side = probe.choice([False, True], size=5)
    args = residual, x0, residual(x0), h, side, "3-point"
    expected = _numdiff._dense_difference(*args)
    packed = exotic_claret._candidate_inputs(sample)
    dense, remember = exotic_claret._candidate_derivative(sample, packed, kernel.jacobian,
                                                         lambda *args: None, elca.transit)
    assert dense(*args) is None
    remember(t, sample.prior)
    actual = dense(*args)
    reference = legacy.jacobian(packed, n)
    assert (actual is None) == (reference is None)
    if i >= 350:
        assert actual is not None
    if actual is not None:
        assert actual.tobytes() == reference.tobytes() == expected.tobytes() and actual.strides == expected.strides
        last = x0 + (2 if side[-1] else 1) * np.diag(h)[-1]
        assert np.array([sample.prior[k] for k in names]).tobytes() == last.tobytes()
        checked += 1
assert checked > 295
print(f"Verified {verified} orbits and {checked} central and one-sided three-point Jacobians.")

fitter = cli["lc_fitter"]
assert candidate_fitter(fitter).fit_LM is not fitter.fit_LM
original = cli["fit_lightcurve"]
baseline = capture_fit_rows(original)
times = 2460717.074 + np.linspace(-.06, .08, 387)
am = 1.15 + np.linspace(-.2, .7, len(times)) ** 2
for ecc in (0., .12):
    params = dict(midT=2460717.074, pPer=1.354, midTUnc=.0003, pPerUnc=.000001,
                  rprs=.13, aRs=5.5, inc=87., ecc=ecc, omega=26.)
    shape = cli["transit"](times, dict(tmid=params["midT"], per=1.354, rprs=.13, ars=5.5,
                                     inc=87., ecc=ecc, omega=26., u0=u[0], u1=u[1], u2=u[2], u3=u[3]))
    target = shape * 1e5 * np.exp(-.02 * am) * (1 + rng.normal(0, .002, len(times)))
    target[11] *= 1.2
    for comp in [np.ones(len(times)), 1e5 * (1 + rng.normal(0, .002, len(times)))]:
        args = (times, target, comp, am, u, params, times)
        np.random.seed(42)
        expected, t1, c1 = baseline(*args)
        state = np.random.bytes(4096)
        np.random.seed(42)
        with (patch.object(exotic_claret, "_candidate_derivative", wraps=exotic_claret._candidate_derivative) as setup,
              guarded_fitting(cli), cached_transit_models()):
            trial, t2, c2 = cli["fit_lightcurve"](*args)
            assert setup.called
            assert "transit_upsample" not in vars(trial)
            actual = copy.deepcopy(trial)
            # The same clipped measurements again are not fitted a second time.
            reuse = cli["fit_lightcurve"].__wrapped__.__wrapped__.__globals__["lc_fitter"].__wrapped__
            np.random.seed(42)
            again, t3, c3 = cli["fit_lightcurve"](*args)
            assert (reuse.hits, reuse.misses, reuse.unkeyed) == (1, 1, 0) and again is not trial
            repeated = copy.deepcopy(again)
        assert type(actual) is fitter and cli["lc_fitter"] is fitter
        assert cli["fit_lightcurve"] is original and state == np.random.bytes(4096)
        assert t1.tobytes() == t2.tobytes() == t3.tobytes() and c1.tobytes() == c2.tobytes() == c3.tobytes()
        for retained in (actual, repeated):
            assert type(retained) is fitter and vars(expected).keys() == vars(retained).keys()
            for key, value in vars(expected).items():
                got = getattr(retained, key)
                if isinstance(value, np.ndarray):
                    assert got.tobytes() == value.tobytes(), key
                else:
                    assert got == value, key
print("Verified 1000 Claret geometries, clipping, retained rows, reused fits and full circular and eccentric fits.")

from app.exotic_sampling import reproducible_sampling
import random
def nested(optimized):
    prior = dict(rprs=.1, per=3., ars=12., ecc=0., inc=88.5, omega=90., tmid=2460641.5,
                 u0=.4, u1=.2, u2=.1, u3=.05, a1=1., a2=0.)
    times = np.linspace(prior["tmid"]-.08, prior["tmid"]+.08, 60)
    airmass = np.linspace(1., 1.8, len(times))
    flux = elca.transit(times, prior) * np.exp(.015*airmass) + np.sin(np.arange(len(times))) * 2e-5
    bounds = dict(rprs=[0., .125], tmid=[prior["tmid"]-.005, prior["tmid"]+.005], inc=[83.5, 90.], a2=[-3., 3.])
    np.random.seed(20261021)
    random.seed(20261021)
    original = elca.transit
    from contextlib import nullcontext
    with (cached_transit_models() if optimized else nullcontext()) as model, reproducible_sampling() as protocol:
        if optimized:
            assert model.original is not original
        fit = elca.lc_fitter(times, flux, np.full(len(times), .0002), airmass, prior, bounds, mode='ns', verbose=False)
    assert elca.transit is original
    posterior = fit.results["weighted_samples"]
    return (fit.parameters, fit.errors, fit.quantiles, fit.results["ncall"], protocol["fits"],
            *(value.tobytes() for value in (fit.model, fit.detrended, fit.residuals, posterior["points"],
                                             posterior["weights"], posterior["logl"])), np.random.bytes(4096))

assert nested(False) == nested(True)
print("Verified identical UltraNest samples, weights, likelihoods, uncertainty estimates, outputs and random stream.")
`);
