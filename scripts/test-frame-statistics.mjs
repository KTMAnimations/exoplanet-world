//run against packaged pyodide sources
import path from "node:path";
import { loadRuntime } from "../services/worker/app/exotic_runtime.mjs";

const { python } = await loadRuntime(path.resolve(process.argv[2] ?? "public/browser"),
  path.resolve(process.argv[3] ?? ".browser-build/bytecode-runtime"), undefined,
  { photometryOnly: true, bytecodeCache: false });
python.runPython(`
from unittest.mock import patch
import hashlib
import numpy as np
from app import frame_statistics as kernel, frame_statistics_data
from app.frame_checks import image_statistics
from app.image_analysis import ImageAnalysis

assert kernel._verified_kernel() is not None
rng = np.random.default_rng(413)
verified = 0
def compare(data, active):
    global verified
    before = hashlib.sha256(data.tobytes()).digest()
    with patch.object(kernel, "frame_statistics", return_value=None):
        expected = image_statistics(data)
    analysis = ImageAnalysis(data)
    result = image_statistics(data, analysis=analysis)
    assert ("finite" not in vars(analysis)) == active, (data.shape, data.dtype, verified)
    assert expected == result, (expected, result)
    if active:
        finite = data[np.isfinite(data)]
        median = np.median(finite)
        noise = 1.4826 * np.median(np.abs(finite - median))
        want = (finite.size, np.count_nonzero(finite == finite.max()), finite.min(), finite.max(), median, noise)
        got = (*analysis.counts, *analysis.limits, *analysis.sky)
        assert np.asarray(got).tobytes() == np.asarray(want).tobytes(), (want, got)
    assert hashlib.sha256(data.tobytes()).digest() == before
    verified += 1

for i in range(24):
    shape = (1024 + i, 1024 + i % 5)
    pixels = rng.normal((-1)**i * (i + 1), .3 + i, shape)
    if i % 3 == 0:
        pixels.flat[::37] = np.nan
        pixels.flat[::53] = np.inf
        pixels.flat[::71] = -np.inf
    pixels[5:9, 5:9] = 10000.
    compare(pixels, True)
compare(rng.normal(size=(2048, 2048)), True)
compare(pixels.astype(np.float32), False)
compare(pixels.astype(">f8"), False)
compare(pixels[:, ::-1], False)
compare(pixels[::2], False)
for fill in (0., 1., np.nan, np.inf):
    compare(np.full((1024, 1024), fill), False)
#aliasing must use exact fallback
aliased = rng.normal(size=(1024, 1024))
aliased.flat[::16] += 1e5
compare(aliased, False)
crowded = np.ones((2048, 1024))
crowded.flat[::32] = np.linspace(0., 2., 65536)
compare(crowded, False)

kernel._verified_kernel.cache_clear()
with patch.object(frame_statistics_data, "WASM_SHA256", "0" * 64):
    assert kernel._verified_kernel() is None
    compare(pixels, False)
kernel._verified_kernel.cache_clear()
with patch.object(kernel, "_compile", side_effect=MemoryError):
    compare(pixels, False)
kernel._verified_kernel.cache_clear()
assert kernel._verified_kernel() is not None
compare(pixels, True)
print(f"Verified {verified} frame statistics and fallback cases")
`);
