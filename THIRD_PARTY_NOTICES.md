# Third-party notices

## Pandora exomoon model

`services/worker/app/moons/vendor/pandoramoon` contains Pandora 1.3 by Michael
Hippke and contributors, under GPL-3.0. Its complete licence and per-file source
hashes are included beside the code. `scripts/vendor-moons-pandora.py` reproduces
the pinned distribution and the local adaptations. Documented corrections use
floor for negative transit epochs and a converged Kepler solve for eccentric
moon coordinates; the original occultation bodies are retained.
`app.moons.acceleration` dispatches their decorators to
native Numba (without fast-math) or the same Python/NumPy bodies in WebAssembly.
The Pandora dependency and adaptations retain their GPL terms; the repository's
MIT notice does not replace the dependency's licence.

Source: https://github.com/hippke/Pandora

Scientific reference: Hippke & Heller (2022), *Pandora: A fast open-source
exomoon transit detection algorithm*, A&A 662, A37,
https://doi.org/10.1051/0004-6361/202243129.

## Astropy BLS

`services/worker/app/discovery/bls.py` embeds a modified Astropy 6.1.7 BLS kernel
under its BSD 3-Clause license, Copyright (c) 2011–2024, Astropy Developers.
The complete license is embedded beside the C source, included in local helper
packages and scientific source exports. Modifications reuse sorted cycle indices
and skip objective square roots only for conservatively subwinning scores.
https://github.com/astropy/astropy/tree/v6.1.7/astropy/timeseries/periodograms/bls

## Apple Metal BLS

`services/worker/app/discovery/bls_metal.py` ports the BSD-3-Clause Astropy
BLS algorithm described above to Apple Metal. It preserves binary64 arithmetic,
ordered cadence accumulation, and the original duration/phase tie order.

`bls_metal_float64.py` embeds the unmodified `dist/softfloat64.metal` from
https://github.com/guyfischman/metal-softfloat at revision
`8b6c592e2e383040fe2778bed8dda7904df284b1`. The MIT and BSD-3-Clause licenses,
including the Berkeley SoftFloat attribution, are embedded in that file and
included in scientific source exports. No reduced-precision or flush-to-zero
variant is used.

## Browser disk storage

`@sqlite.org/sqlite-wasm` 3.54.1-build1 packages SQLite's public-domain core with
an Apache-2.0 licensed ECMAScript module wrapper.
https://github.com/sqlite/sqlite-wasm
Its distributed license is included in browser builds at
`/browser/licenses/sqlite-wasm-3.54.1.txt`.

`hash-wasm` 4.12.0 provides streaming SHA-256 under the MIT License,
Copyright (c) 2020 Dani Biró.
https://github.com/Daninet/hash-wasm
Its full license is included at `/browser/licenses/hash-wasm-4.12.0.txt`.

## TransitLab

The server-side ASTAP adapter, comparison-star suggestion algorithms, robust frame
screening, report importer and educational transit geometry are adapted or informed
from ArtTrail/TransitLab, revision 25cbe7d017511fa72582cea109d46b5fac1ccbc3.
https://github.com/ArtTrail/TransitLab

MIT License

Copyright (c) 2026 Arthur T. Trail

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## LEO-Vetter

`services/worker/app/discovery/leo_native.py` is a GPL-3.0-or-later native
executor for the same LEO SES/MES window arithmetic. It preserves chronological
selection and qualifies its results against the installed NumPy runtime before
use. Its pairwise reduction ordering follows NumPy 1.26.4's BSD-3-Clause
`numpy/core/src/umath/loops_utils.h.src`; the arithmetic is implemented separately.
https://github.com/numpy/numpy/blob/v1.26.4/numpy/core/src/umath/loops_utils.h.src
The complete GPL license remains embedded in `leo_ses.py` alongside the executor
in local helper packages and scientific source exports.

The native `services/worker/app/discovery/leo_ses.py` adapter is derived from
LEO-Vetter 1.2.0 by Michelle Kunimoto and collaborators:
https://github.com/mkunimoto/LEO-Vetter

That file is licensed under GPL-3.0, as marked in its header; the complete upstream
license is embedded in it and accompanies scientific source exports. It replaces
repeated weight calculations and index sorting with equivalent operations. The
published scientific formulas and flagging thresholds are retained. Other project
files retain their existing licenses.

## Published transit-event forecasts

`src/data/published-transit-events.json` adapts the data behind the figure in
Agol et al. (2024), *Updated Forecast for TRAPPIST-1 Times of Transit for All
Seven Exoplanets Incorporating JWST Data*, https://doi.org/10.3847/2515-5172/ad8b46,
licensed under Creative Commons Attribution 4.0:
https://creativecommons.org/licenses/by/4.0/ . The table is reorganized by planet,
times are rounded to 1e-9 day, and uncertainty is conservatively bounded as
documented in `docs/planet-recommendations.md`. No endorsement is implied.
