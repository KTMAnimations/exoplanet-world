# Exomoon result plots

Result pages use BokehJS, the plotting engine used by Lightkurve's interactive
Kepler/TESS tools. Lightkurve's notebook widgets require a Jupyter server; the
website instead calls Bokeh's supported JavaScript plotting API directly.

- [Lightkurve in ASCL, 1812.013](https://ascl.net/1812.013)
- [Lightkurve interactive tools and Bokeh](https://lightkurve.github.io/lightkurve/tutorials/1-getting-started/interactively-inspecting-data.html)
- [NASA TESS visual-inspection tutorial](https://heasarc.gsfc.nasa.gov/docs/tess/Visual-inspection-Tutorial.html)
- [BokehJS 3.4.1 API](https://docs.bokeh.org/en/3.4.1/docs/user_guide/advanced/bokehjs.html)

The pinned 3.4.1 library is already present in the verified Pyodide distribution.
The public plotting route verifies that wheel's SHA-256 and serves only its two
plotting scripts and license, cached in memory and HTTP caches. It does not
duplicate the package on disk, download a CDN script, or start a scientific worker.

The upper panel shows the stored normalized flux, one-sigma uncertainties and
stored model predictions. The optional **Flux residuals** panel shares its time axis and shows
(observed minus selected model) × 10⁶ ppm, with the same measurement errors.
Selecting the exomoon model updates both the curve and the residual reference.
Flux residuals are collapsed initially so the light curve is followed by the
timing history across transits.
No additional smoothing, filtering, detrending or fitting occurs in the viewer.
Stored display bins are labelled as such; original cadence fits remain unchanged.
Timing plots use the recorded midpoints and uncertainties and identify their
reference ephemeris. Measurement histories use the shared ephemeris below;
standalone orbital results retain their saved timing reference.
Flagged measurements are excluded from the default timing plot, with an explicit
checkbox to include them. Their complete uncertainties and quality reasons stay
in the measurement table. The axis always includes every displayed uncertainty;
it never clips a poor fit to make the plot look more precise.

Plots support pan, box/wheel zoom, hover, reset, PNG export and CSV export with
explicit units. Polling unchanged results preserves zoom; changing transit
disposes the old Bokeh document. Existing measurement tables and evidence export
remain available alongside the canvas plots.

Older measurement results may predate saved plot arrays. Opening one requests
`GET /api/moons/runs/{run}/curves`; a 202 response displays loading and is polled
until ready. Archive errors offer an explicit retry. Recovery uses the original
task's product and companion catalogue, verifies the original FITS checksum and
decoder, evaluates the saved transit/baseline parameters, and checks that each
window has exactly the saved cadence count. No optimizer or survey task runs.
Accepted results and contribution credits remain unchanged. Recovered displays
are identified separately in the evidence export, with source checksum/version.
Unfitted windows show observed flux and the recorded failure reason, without a
model or residual panel.

Derived JSON artifacts share the existing bounded input cache and its TTL,
eviction, file integrity, reservation and transfer-pin rules. Two recoveries may
run concurrently; there is no unbounded queue. Cache reservations prevent repeat
work across concurrent viewers. Evicted plots can be regenerated from MAST;
observations and accepted results are never deleted by this path.

## Browsing a planet's full transit history

The light-curve selector and previous/next buttons span all completed measurement
runs for the planet. The selector counts observed transits (for example, 13 of
16); the orbit number in the plot is the original run's ephemeris index, not a
count of recorded observations. Selecting a timing point opens its light curve;
changing the displayed transit highlights its timing point without discarding
the timeline's zoom. Curves load only for the selected run/transit. Small sectors
share one cached artifact; `?cycle=` can recover an event omitted from a larger
run's 24-event saved preview.

The lower plot shows observed minus calculated midpoint (seconds) against the
absolute observed midpoint (BTJD), with the full gaps between sectors. A single
linear ephemeris is fitted by inverse-variance weighting to at least three
unflagged midpoints across the planet's completed sectors. Epoch indices are
aligned from absolute time using the catalogue period, so independent run-local
orbit numbers cannot collide. Duplicate measurements of one transit contribute
once, preferring an unflagged midpoint and then the smaller reported uncertainty.
The evidence export includes this derived timing view separately from accepted
results. This is a display of timing residuals, not a periodicity significance or
an exomoon detection; no sinusoid is invented or interpolated through data gaps.

The observed-minus-calculated approach follows standard
[transit timing analysis](https://arxiv.org/abs/0909.1564). On the 15 unflagged
HD 219134 c transits, the viewer's fit and the existing scientific pipeline's
shared ephemeris agree in residuals to better than 0.00001 seconds.

Regression checks:

```sh
runtime/discovery-science-venv/bin/python scripts/test-moons-plot-recovery.py
runtime/discovery-science-venv/bin/python scripts/test-moons-api.py
node --experimental-strip-types --test scripts/test-moons-plots.mjs
runtime/discovery-science-venv/bin/python scripts/test-moons-plots-ui.py
MOONS_UI_URL=https://exoplanet.world runtime/discovery-science-venv/bin/python scripts/test-moons-legacy-ui.py
```

The last check reads the actual five legacy HD 219134 c runs in Chrome, including
6925558e (sector 84), browses all 16 transits, clicks a timing point to open its
light curve, checks previous/next, quality filtering and PNG/CSV exports, and
checks the 390-pixel phone layout. It does not contribute
compute or publish results. Browser output lives in `output/playwright/moons-recovery`.
