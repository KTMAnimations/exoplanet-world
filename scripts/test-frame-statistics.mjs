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
from app.frame_checks import image_statistics, _peak_indices
from app.image_analysis import ImageAnalysis

assert kernel._verified_kernel() is not None
rng = np.random.default_rng(413)
verified = 0
def compare(data, active):
    global verified
    before = hashlib.sha256(data.tobytes()).digest()
    with patch.object(kernel, "frame_statistics", return_value=None), patch.object(kernel, "bright_indices", return_value=None):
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


verified_peaks = 0
def check_peaks(data, threshold, active=True):
    global verified_peaks
    verified_peaks += 1
    before = hashlib.sha256(data.tobytes()).digest()
    center = data[3:-3, 3:-3]
    with patch.object(kernel, "bright_indices", return_value=None):
        expected = _peak_indices(data, center, threshold)
    selected = kernel.bright_indices(data, threshold)
    assert (selected is not None) == active
    if active:
        crossing = np.nonzero(np.isfinite(center) & (center > threshold))
        for a, b in zip(selected, crossing):
            assert a.dtype == b.dtype and a.tobytes() == b.tobytes()
    result = _peak_indices(data, center, threshold)
    for a, b in zip(result, expected):
        assert a.dtype == b.dtype and a.tobytes() == b.tobytes()
    assert hashlib.sha256(data.tobytes()).digest() == before

#strict ties, margins, quiet payloads and masks
bright = rng.normal(size=(1025, 1027))
bright[::17] = np.nan
bright[8, :6] = 10., 10., 10., 9., 10., 10.
bright[100:102, 70:72] = 123.
bright[3, -4] = 100.
bright.view(np.uint64)[7, 90] = 0xfff8000000000001
bright.flat[524286:524291] = 5., np.inf, -np.inf, 5., 7.
check_peaks(bright, 4.)
check_peaks(bright, 5.)
check_peaks(bright, 123.)
check_peaks(bright, np.inf, False)
check_peaks(bright[:, ::-1], 4., False)
check_peaks(bright.astype(">f8"), 4., False)
check_peaks(bright.astype(np.float32), 4., False)
check_peaks(bright[:500], 4.)
check_peaks(bright[:250], 4., False)
check_peaks(np.asfortranarray(bright), 4., False)
limited = np.zeros((1024, 1024))
limited.flat[::16] = 1.
limited[70, 91] = -0.
check_peaks(limited, -0.)
limited.flat[-1] = 1.
check_peaks(limited, 0., False)
limited.flat[-1] = 0.
limited.view(np.uint64)[-1, -1] = 0x7ff0000000000001
with np.errstate(invalid="ignore"):
    check_peaks(limited, 0., False)
for policy in ("warn", "raise", "ignore"):
    with np.errstate(all=policy):
        assert kernel.bright_indices(limited, 0.) is None
        check_peaks(bright, np.float64(4.))

#optional allocation failures preserve all indices
measure, above = kernel._verified_kernel()
assert above is not None
def unavailable(*args):
    raise MemoryError
with patch.object(kernel, "_verified_kernel", return_value=(measure, unavailable)):
    check_peaks(bright, 4., False)
with patch.object(kernel, "_verified_kernel", return_value=(measure, None)):
    check_peaks(bright, 4., False)

kernel._verified_kernel.cache_clear()
with patch.object(frame_statistics_data, "WASM_SHA256", "0" * 64):
    assert kernel._verified_kernel() is None
    check_peaks(bright, 4., False)
    compare(pixels, False)
kernel._verified_kernel.cache_clear()
with patch.object(kernel, "_compile", side_effect=MemoryError):
    compare(pixels, False)
kernel._verified_kernel.cache_clear()
assert kernel._verified_kernel() is not None
compare(pixels, True)
for shape in ((480, 640), (1023, 1024), (500, 600), (499, 600), (513, 513)):
    medium = rng.normal(700., 12., shape)
    medium.flat[::19] = np.nan
    medium.flat[::737] = 30000.
    compare(medium, medium.size >= 300000)
    check_peaks(medium, 760., medium.size >= 300000)
print(f"Verified {verified} frame statistics and {verified_peaks} peak selection cases")
`);
