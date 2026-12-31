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
from scipy.optimize import _numdiff
from app import exotic_centroids as centroids

rng = np.random.default_rng(249)
kernel = centroids.centroid_kernel()
psf = cli["gaussian_psf"]
assert kernel(np.ones(100), 962) is None
for i in range(500):
    height, width = (31, 31) if i % 4 == 0 else rng.integers(2, 32, size=2)
    pixels = rng.normal(1000., 15., (height, width)).astype(("<f4", "<f8", ">f4", ">f8")[i % 4])
    y, x = np.mgrid[:height, :width] + rng.integers(0, 32768)
    parameters = np.array([x.mean() + rng.uniform(-6., 6.), y.mean() + rng.uniform(-6., 6.),
                           rng.uniform(1., 1.e7), *rng.uniform(.5, 20., 2), rng.uniform(-.78, .78), 1000.])
    if i % 8 == 0:
        parameters[3:6] = .5, 20., -0.
    if i % 11 == 0:
        parameters[2] = 0.
    sides = rng.integers(0, 2, 7).astype(bool)
    step = np.maximum(1., np.abs(parameters)) * np.finfo(float).eps ** (1. / 3.)
    step[sides] *= rng.choice([-1., 1.], size=sides.sum())
    def residual(p):
        return (pixels - psf(x, y, *p)).flatten()
    initial = residual(parameters)
    expected = _numdiff._dense_difference(residual, parameters, initial, step, sides, "3-point")
    packed = np.concatenate((parameters, step, sides, x.ravel(), y.ravel(), pixels.ravel(), initial))
    before = packed.tobytes()
    actual = kernel(packed, pixels.size)
    assert actual is not None and actual.tobytes() == expected.tobytes(), i
    assert packed.tobytes() == before

original = cli["fit_centroid"]
status = cli["plateStatus"]
status.initializeFilenames(["000000.fits", "000001.fits"])
status.setCurrentFilename("000001.fits")
calls = 0
def measured(packed, n):
    global calls
    calls += 1
    return kernel(packed, n)
def guarded(solver):
    with patch.object(centroids, "centroid_kernel", return_value=solver):
        return centroids.guarded_centroid(original, cli["mesh_box"], status)
fast = guarded(measured)
yy, xx = np.mgrid[:68, :85]
for i in range(40):
    xy = [9., 8.] if i % 4 == 0 else [41., 30.]
    center = xy + rng.uniform(-1., 1., 2)
    image = psf(xx, yy, *center, rng.uniform(200., 5000.), *rng.uniform(1., 3., 2), rng.uniform(-.6, .6), 1024.)
    image += rng.normal(0., 2., image.shape)
    if i % 3 == 0:
        image = image.astype(np.float32)
    if i % 2:
        image = image.astype(image.dtype.newbyteorder(">"))
    count_before = calls
    options = dict(box=7 if i % 5 == 0 else 15, weightedcenter=i % 2 == 0)
    before = image.tobytes()
    expected = original(image, xy, 0, **options)
    actual = fast(image, xy, 0, **options)
    assert expected.tobytes() == actual.tobytes(), i
    assert before == image.tobytes() and calls > count_before, (i, image.dtype)
assert calls > 100
before = calls
custom = lambda *args: psf(*args) + 1.
assert fast(image, xy, 0, custom).tobytes() == original(image, xy, 0, custom).tobytes()
assert fast(image, xy, 0, box=18).tobytes() == original(image, xy, 0, box=18).tobytes()
integer = image.astype(">u2")
assert fast(integer, xy, 0).tobytes() == original(integer, xy, 0).tobytes()
assert calls == before
slow = guarded(None)
for i in range(16):
    masked = image.astype(("<f4", "<f8", ">f4", ">f8")[i % 4])
    masked[18 + i // 4, 33:42] = np.nan
    masked[37, 43] = np.inf
    count_before = calls
    before = masked.tobytes()
    expected = slow(masked, xy, 0)
    actual = fast(masked, xy, 0)
    assert np.isfinite(actual).all() and expected.tobytes() == actual.tobytes(), i
    assert calls > count_before and masked.tobytes() == before
assert fast.masked_fits == slow.masked_fits == 16
count_before = calls
assert fast(masked, xy, 0, custom).tobytes() == slow(masked, xy, 0, custom).tobytes()
assert calls == count_before
on_core = masked.copy()
on_core[int(xy[1]), int(xy[0])] = np.nan
assert np.isnan(fast(on_core, xy, 1)).all() and calls == count_before

def wrong_on_mask(packed, n):
    return np.zeros((n, 7)) if n < 961 else measured(packed, n)
independent = guarded(wrong_on_mask)
assert independent(image, xy, 0).tobytes() == original(image, xy, 0).tobytes()
assert independent(masked, xy, 0).tobytes() == slow(masked, xy, 0).tobytes()

def broken(*args):
    raise RuntimeError("kernel unavailable")
for unavailable in (broken, lambda packed, n: np.zeros((n, 7))):
    fallback = guarded(unavailable)
    assert original(image, xy, 0).tobytes() == fallback(image, xy, 0).tobytes()
    assert fallback(masked, xy, 0).tobytes() == slow(masked, xy, 0).tobytes()
print(f"Verified 500 Gaussian Jacobians, 40 complete and 16 masked fits with {calls} kernel calls and fallback.")
`);
