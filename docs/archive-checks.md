# Investigation archive checks

Every investigation run after `investigation-4` checks public archives around the
star, after the transit and pixel checks. The checks look for the false positives
that TESS's 21″ pixels cannot rule out, and for existing data that could follow the
signal up. Code: `services/worker/app/discovery/archive_checks.py`.

| Check | Source | Question |
| --- | --- | --- |
| Nearby stars | Gaia DR3 (`gaiadr3.gaia_source`, 3′ cone, cached 30 days) | Which stars within 2.5′ are bright enough to cause the signal? |
| Target quality | Gaia DR3 RUWE, `non_single_star`, `ipd_frac_multi_peak` | Does Gaia see signs of an unresolved companion? |
| Known variable stars | VSX (`B/vsx`), ASAS-SN (`II/366`), ZTF periodic variables (`J/ApJS/249/18`), Gaia DR3 `vari_eclipsing_binary` | Is a catalogued variable within 2.5′ at the signal's period? |
| ZTF photometry | IRSA ZTF light-curve API, 2.5′ cone, g and r | Does a nearby star dim at the predicted transit times? |
| Rubin photometry | RSP TAP, `dp2.Object` / `dp2.ForcedSource` | The same, for Rubin DP2 fields, when `RSP_TOKEN` is configured |
| LCO archive | LCO Science Archive `frames/?covers=POINT(ra dec)`, public BANZAI frames | Were public frames taken during predicted transits? |

Each response is saved compressed in `archive-evidence/` with its URL, query and
SHA-256, and the full result in `archive-checks.json`; both are in the report export.
ZTF keeps only the light curves it used, with the SHA-256 and size of the full cone
response. LCO's signed download links are dropped because they expire. A failed service marks
only its own check unavailable. The report then offers **Retry checks**, a retry is
also scheduled automatically (at most three attempts), and completed checks are
reused instead of being queried again.

## Method

- **Could cause the signal.** A star could cause the signal if a total eclipse of it
  would produce the TESS depth: `depth × 10^(0.4 ΔRP) ≤ 1`. Gaia G_RP approximates
  the TESS band. Sources without G_RP use G − 1, which is brighter than G_RP for
  most stars and so errs towards keeping them.
- **Target counterpart.** The target's DR3 source comes from Gaia's official DR2→DR3
  neighborhood table. Failing that, it is the only DR3 source within 2″ of the
  TIC position whose G_RP is within 1 mag of Tmag. When Gaia resolves several
  sources within 2″, the check reports the blend: TESS sees them as one star, and
  the signal could come from any of them.
- **Timing.** The ephemeris is a joint fit to the TESS sectors when one exists:
  discovery follow-up, or the fit a catalog investigation makes when the catalog
  publishes no usable uncertainties (SPOC TCEs). Otherwise it is the published
  period and epoch with their uncertainties, assuming zero covariance. `σ(t)² = σ_epoch² + 2n·cov + n²σ_period²` after `n`
  cycles. A ZTF, Rubin or LCO point is used only where 3σ is less than half the
  duration, so no point is placed in or out of transit by guesswork. ZTF HJD is
  corrected by TT − UTC (69.184 s); Rubin MJD TAI and LCO UTC times are converted to
  BJD_TDB with astropy.
- **Depth at the predicted times.** The depth is the mean in-transit flux, within
  half the duration less 3σ, relative to the out-of-transit median, beyond half the
  duration plus 3σ. Its error is the robust out-of-transit scatter divided by
  √(independent events), which treats one night's points as correlated. A star is
  **eclipsing** when the depth is at least 5σ and at least a quarter of the depth it
  would need. It is **cleared** when depth + 3σ is below half the depth it would
  need; the factor of two allows for colour differences between ZTF and TESS.
  Otherwise it is **inconclusive**. Each star takes its best verdict across its ZTF
  fields and filters.
- **Period match.** A catalogued period matches when it is within 0.2% of 1/3, 1/2,
  1, 2 or 3 times the signal period. An eclipsing binary or other variable at a
  matching period is a concern. A VSX exoplanet transit (type EP) at the same
  period marks the signal as a known planet.
- **LCO frames.** Frames are grouped by night, telescope, instrument, filter and
  archive object. A frame is in transit when its exposure overlaps the predicted
  transit. Baseline frames before and after must lie beyond 3σ of the transit. At
  most 10 pages are read (1,000 frames anonymously, 10,000 with an LCO token), and
  the list is cached for a day.

These thresholds are stated conventions, not a calibrated false-positive
probability. A concern from **Nearby stars** or **Known variable stars**, or a known
planet, keeps an investigation from **Ready for review**. Unevaluated or
unavailable archive checks do not: TOIs are routinely released with nearby stars
still to be cleared by ground photometry.

## Coverage and limits

- ZTF covers declinations north of −31° and saturates near 12.5 mag, so it usually
  checks neighbors rather than the TESS target. How far back ZTF data can be folded
  depends on the measured timing precision.
- Rubin DP2 covers only its released fields, needs the server's RSP token and
  saturates near 16 mag.
- ASAS-SN and other surveys enter through their variable-star catalogs, not their
  light curves. ASAS-SN's 8″ pixels blend most neighbors, and its precision only
  detects eclipses deeper than about 1%.
- Gaia DR3 does not resolve companions closer than about 0.5–1″; imaging is still
  needed for those.

## Examples (26 October 2026)

- **TIC 178367145.01:** VSX lists WASP-180A, a known transiting planet 6″ away at
  the same period. Second look now also hides this TCE, because TOI 966.01 is on
  the neighboring TIC.
- **TIC 214517426.01:** Gaia DR3 resolves two stars of equal brightness 1″ apart
  at the TIC position. Seven more stars within 2.5′ could cause the signal. The
  star is south of ZTF's sky, and none of the 11 public LCO frames was taken
  during a predicted transit.

## Checks

```sh
PYTHONPATH=services/worker:services python -m unittest discover -s services/worker/tests -p test_archive_checks.py
node --experimental-strip-types --test scripts/test-investigation-archive.mjs
```
