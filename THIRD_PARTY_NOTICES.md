# Third-party notices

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

## Scientific calculations

The paired inverse cosine in `services/worker/kernels/claret-flux.c` uses the
positive branch of Sun's fdlibm `acos` as implemented in FreeBSD msun
(`src/e_acos.c`) and Rust libm (`src/math/acos.rs`).

Copyright (C) 1993 by Sun Microsystems, Inc. All rights reserved.

Developed at SunSoft, a Sun Microsystems, Inc. business.
Permission to use, copy, modify, and distribute this
software is freely granted, provided that this notice
is preserved.

The bounded three-point numerical differentiation and trust-region calculations
use SciPy 1.12.0 algorithms from `scipy/optimize/_numdiff.py`,
`scipy/optimize/_lsq/common.py` and `scipy/optimize/_lsq/trf.py`.

Copyright (c) 2001-2002 Enthought, Inc. 2003-2024, SciPy Developers.
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

1. Redistributions of source code must retain the above copyright
   notice, this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above
   copyright notice, this list of conditions and the following
   disclaimer in the documentation and/or other materials provided
   with the distribution.

3. Neither the name of the copyright holder nor the names of its
   contributors may be used to endorse or promote products derived
   from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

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

## Published transit-event forecasts

`src/data/published-transit-events.json` adapts the data behind the figure in
Agol et al. (2024), *Updated Forecast for TRAPPIST-1 Times of Transit for All
Seven Exoplanets Incorporating JWST Data*, https://doi.org/10.3847/2515-5172/ad8b46,
licensed under Creative Commons Attribution 4.0:
https://creativecommons.org/licenses/by/4.0/ . The table is reorganized by planet,
times are rounded to 1e-9 day, and uncertainty is conservatively bounded as
documented in `docs/planet-recommendations.md`. No endorsement is implied.

## Roman commissioning field

The 1,000 rows in `services/worker/app/roman/data/rehearsal_sources.csv`
are adapted from Terry et al. (2026), [Roman F146 source catalog](https://doi.org/10.5281/zenodo.24993197)
under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
The subset uses selected field 3, WFI06 stars with renamed, rounded columns,
the original zero-based file index and no implied endorsement.
The [associated paper](https://arxiv.org/abs/2612.19240) describes the photometry.
The corresponding visit list is a selection from STScI's
[High-Cadence Time Series Datasets](https://roman-docs.stsci.edu/roman-news-hub/roman-commissioning-datasets/high-cadence-time-series-datasets).

The worker uses the separately installed [VBMicrolensing](https://github.com/valboz/VBMicrolensing)
library (LGPL-3.0) for binary lenses, and
[batman](https://github.com/lkreidberg/batman) (GPL-3.0) for transit models.
