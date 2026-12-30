//run after building browser assets
import path from "node:path";
import { loadRuntime } from "../services/worker/app/exotic_runtime.mjs";

const { python } = await loadRuntime(path.resolve(process.argv[2] ?? "public/browser"),
  path.resolve(".browser-build/bytecode-runtime"), undefined, { bytecodeCache: false });
python.runPython(`
import copy, runpy
import numpy as np
from browser_support import initialize, install_host_transport

initialize()
def offline(request):
    raise AssertionError("Unexpected reference request: " + request)
install_host_transport(offline)
cli = runpy.run_module("exotic.exotic", run_name="exotic.exotic")["main"].__globals__
from app import exotic_claret
from app.exotic_candidates import candidate_fitter
from app.exotic_fit_rows import capture_fit_rows
from app.exotic_fitting import guarded_fitting
from app.exotic_transit_cache import cached_transit_models
from pylightcurve.models.exoplanet_lc import transit_flux_drop

kernel = exotic_claret.claret_kernel()
rng = np.random.default_rng(203)
u = [.45, -.1, .35, -.08]
for p in [.0001, .13, .49999]:
    # Single-column NumPy sums have a different evaluation order.
    assert kernel(u, p, np.array([.51, 3.])) is None
    assert kernel(u, p, np.array([np.nan, 1.])) is None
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
    assert z.tobytes() == before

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
        with guarded_fitting(cli), cached_transit_models():
            trial, t2, c2 = cli["fit_lightcurve"](*args)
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
from exotic.api import elca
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
