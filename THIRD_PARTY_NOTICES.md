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
