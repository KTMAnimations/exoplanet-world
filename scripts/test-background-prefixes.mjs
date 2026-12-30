//run after building browser assets
import path from "node:path";
import { loadRuntime } from "../services/worker/app/exotic_runtime.mjs";

const { python } = await loadRuntime(path.resolve(process.argv[2] ?? "public/browser"),
  path.resolve(".browser-build/bytecode-runtime"), undefined, { bytecodeCache: false, photometryOnly: true });
python.runPython(`
from unittest.mock import patch
import numpy as np
from app import exotic_background_prefixes as prefixes, exotic_prefix_data
from app.exotic_host_photometry import worker_kernel

ordinary = prefixes.PrefixStatistics._summarize
fast = prefixes._prefix_kernel()
rng = np.random.default_rng(7127)
checked = 0
for cap in (0, 1, 4, 17, 35, 64, 128):
    y, x = np.indices((2 * cap + 1, 2 * cap + 1), dtype=np.int32)
    radius = np.maximum(np.abs(y - cap), np.abs(x - cap)).ravel()
    n = len(radius)
    near = [0., 2.**-1000, -2.**-1000, np.nextafter(2.**-18, 0.), 2.**-18, -2.**30, 2.**30]
    for array in (rng.normal(10000., 3., n), rng.integers(-150, 300, n), rng.choice(near, n),
                  np.arange(n), -np.arange(n), rng.integers(0, 3, n)):
        for dtype in ("<f8", ">f8"):
            source = array.astype(dtype)
            for selection in (slice(None), np.flatnonzero(radius > cap // 2)):
                pixels, rings = source[selection], radius[selection]
                if not pixels.size:
                    continue
                before = pixels.tobytes(), rings.tobytes()
                actual = fast(pixels, rings, cap)
                expected = ordinary(pixels, rings, cap)
                assert actual is not None and actual.shape == expected.shape and not actual.flags.writeable
                assert actual.tobytes() == expected.tobytes(), (cap, dtype, checked)
                assert before == (pixels.tobytes(), rings.tobytes())
                checked += 1
for value in (-0., np.nan, np.inf, -np.inf, 2.**31, -2.**31):
    assert fast(np.array([value]), np.array([0], np.int32), 0) is None
rings = np.arange(5, dtype=np.int32)
assert fast(np.ones(5), rings, 3) is None
assert fast(np.ones(5), -rings, 5) is None
assert fast(np.ones(5), rings, 129) is None
assert fast(np.ones(5, np.float32), rings, 5) is None
assert fast(np.ones(5), rings.astype(np.int64), 5) is None

#long occupied chains return to numpy
keys = np.arange(145, dtype=np.uint64) + np.uint64(0x3ff00000)
values = ((keys << np.uint64(32)) | keys).view(np.float64)
args = values, np.full(len(keys), 12, np.int32), 12
assert fast(*args) is None
assert prefixes._verified_summary(ordinary, fast)(*args).tobytes() == ordinary(*args).tobytes()
prefixes._summarizer.cache_clear()
with patch.object(exotic_prefix_data, "WASM_SHA256", "0" * 64):
    assert prefixes._summarizer() is ordinary
prefixes._summarizer.cache_clear()

measure, events = worker_kernel()
stars = np.array([[0., 85.2, 72.6], [1., 22.1, 129.8]])
pairs = np.array([(r, w) for r in np.linspace(1.5, 6., 20) for w in np.linspace(6., 15., 19)]) * 2.93
calls = 0
def counted(*args):
    global calls
    result = fast(*args)
    calls += result is not None
    return result
with patch.object(prefixes, "_prefix_kernel", return_value=counted):
    assert prefixes._summarizer() is not ordinary
    for dtype in ("<f8", ">f8"):
        for pixels in (rng.normal(2000., 5., (153, 167)), rng.integers(300, 600, (153, 167))):
            frame = pixels.astype(dtype)
            with patch.object(prefixes, "_summarizer", return_value=ordinary):
                expected = measure(frame.copy(), stars, pairs)
                emitted = events.emitted
            actual = measure(frame.copy(), stars, pairs)
            assert actual.tobytes() == expected.tobytes() and emitted == events.emitted
assert calls == 8, calls
print(f"Verified {checked} histograms, {calls * len(pairs)} apertures and exact fallback.")
`);
