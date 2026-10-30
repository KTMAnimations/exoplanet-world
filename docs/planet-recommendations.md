# Planet suggestions

Suggestions rank catalog identities using FITS target and observing-group names,
then observation timing. Short group aliases are generated from verified host
names and suffixes (initials + catalog number + planet letter), never a
system-specific selection rule. Every recommendation is selected automatically,
including low-confidence guesses.
Confidence and the reason remain visible; there is no separate confirmation step.
The score is a ranking, not a statistical probability that a transit occurred.
Manual choices, including previously confirmed choices, persist across review
reloads and compute locations.

NASA PS period/epoch pairs stay within the same publication. TTV planets remain
eligible, but linear ephemerides alone never give a high-confidence identification.
Published individual-event tables can improve their ranking within the table's
date coverage. Missing timing or an outage still permits a metadata recommendation.
With no distinguishing evidence, a deterministic catalog fallback is labelled low
confidence and is still selected automatically. A nearest transit outside the
frames is explicitly described as outside, not as a detection.

These suggestions never change EXOTIC parameters, timestamps or the conservative
rules used to exclude sibling transits.

## Published event data

`src/data/published-transit-events.json` contains the individual dynamical model
times in Agol et al. (2024), *Updated Forecast for TRAPPIST-1 Times of Transit for
All Seven Exoplanets Incorporating JWST Data*,
https://doi.org/10.3847/2515-5172/ad8b46 (CC BY 4.0).
Source: `T1_forecast_JWST_chi_19Aug2024.csv` from
https://arxiv.org/src/2409.11620 . Retrieval date and original SHA-256 are in JSON.
The first column identifies b through h, the third contains model transit times
in BJD_TDB − 2450000, and the sixth contains timing uncertainties in days.
The adapter retains the larger of the tabulated uncertainty and the difference
between the model time and linear time + O−C (columns four and five).
Model times were checked against the paper's observed JWST times for all seven
planets. Values are retained to 1e-9 day. No extrapolation outside published dates.
The scheduling comparison adds 3σ and a 20-minute allowance for UTC frame times.
This table is one source, not a claim of published TTV forecasts for every system;
other TTV systems use catalog/metadata evidence and explicitly uncertain timing.
