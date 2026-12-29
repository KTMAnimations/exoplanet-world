# Roman catalog checks

Check the **signal**, the **putative host**, and the **nearby field** separately. A reported planet around a star can coexist with another planet. A background binary can reproduce the measured period. A known microlensing event can contain a previously unreported anomaly. No catalog result establishes validation, publication rights, novelty or discovery priority.

## Run a check

For an existing result, use **Check catalogs** or run the following from the project root. This action can send the sky position to the public archives unless the run is offline. Use it only with positions you may disclose.

```bash
python scripts/roman.py catalogs "$RUN_ID" "$RESULT_ID"
```

To check up to ten shortlisted signals during a run, add `--catalog-checks`. The ordinary search leaves network checks off. A local snapshot also triggers checks on the shortlist. An offline example with a file of prior reports follows.

```bash
python scripts/roman.py run upload --curves curves.csv --offline --snapshot events.csv
```

Repeat `--snapshot` for different catalogs. The local inputs are operator-selected paths. Keep archives, cache directories and evidence private. Public queries use the position at the applicable reference epoch, and a targeted follow-up may use an identifier returned by an archive. They exclude local source IDs, photometry, periods, measured times, fit parameters and observer credentials. Unit tests never contact the archives.

## Read the result

| Field | Interpretation |
| --- | --- |
| `status=matched` | A close report agrees with the ephemeris or event time. Read its classification and disposition. A false positive can match. |
| `possible_match` | A relevant report has ambiguous timing, position, association, aliasing, freshness or uncertainty. |
| `no_match_in_checked_catalogs` | No corresponding signal met the screening rules in the completed, configured searches. Inspect the contextual records too. |
| `incomplete`, `missing_coordinates` | Some necessary evidence is missing. Read `checks` and `flags`. |
| `coverage` | `complete`, `partial` or `none` for this set of queries. Even complete coverage leaves unresolved stars, catalog omissions, active survey alerts and new literature. |
| `host` | A positional candidate, multiple plausible sources (`ambiguous`), or `unresolved`. For lensing, a nearby catalog star could be the background source, lens or unrelated blend. |
| `matches` | Prior reports, relation to this signal, classification, separation, original timing, residuals, tolerances and identifiers. `evidence=context` preserves other reports in the same field. |
| `neighbors` | Other resolved field sources. Check variability, astrometry and any same-band blend estimate. |

The private result archive includes the selected normalized records under `context.catalogs.snapshots`. Each public check identifies its endpoint, exact query, retrieval time, remote row count, normalized row count and SHA-256 fingerprints of the response and snapshot. Multiple rows can describe a single star. The interface omits the full snapshots. The digests detect changes and do not authenticate an external publisher.

## Public sources

NASA, Gaia and VIRAC2 position queries ask for at most 257 records. The 257th record marks truncation. Truncated results retain the first 256 rows and report partial coverage. HTTP errors, unparsable data, oversized replies, invalid cache entries and absent queries remain distinguishable from zero rows. Cache writes are atomic. Online checks refresh expired entries, and retain stale evidence with an explicit warning if refresh fails. The request timeout defaults to 12 seconds per position query. The response size limit is 2 MiB.

| Search | Evidence and limits |
| --- | --- |
| [NASA Planetary Systems](https://exoplanetarchive.ipac.caltech.edu/docs/API_PS_columns.html) | One default solution per reported planet, its disposition, controversy flag, reference when supplied, and release-specific Gaia identifiers. A newer ephemeris may exist in the underlying papers. |
| [NASA TESS Objects of Interest](https://exoplanetarchive.ipac.caltech.edu/docs/API_TOI_columns.html) | Includes candidates, known planets and false positives. Preserve the TFOPWG disposition. Depth is converted from ppm to fraction. The published BJD column alone leaves the time scale unspecified. |
| [NASA K2](https://exoplanetarchive.ipac.caltech.edu/docs/API_k2pandc_columns.html) or [NASA microlensing](https://exoplanetarchive.ipac.caltech.edu/docs/API_ML.html) | Transit searches include K2 default solutions and dispositions. Lens searches include historical microlensing solutions. The latter's time of minimum separation lacks a uniform documented time convention and stays unresolved for direct timing comparisons. |
| [Gaia DR4](https://gea.esac.esa.int/archive/documentation/GDR4/Gaia_archive/chap_datamodel/sec_dm_main_source_catalogue/ssec_dm_gaia_source.html) | A 15 arcsecond cone includes source astrometry, variability and RUWE. A single query joins [eclipses](https://gea.esac.esa.int/archive/documentation/GDR4/Gaia_archive/chap_datamodel/sec_dm_variability/ssec_dm_vari_eclipsing_binary.html), [planetary transits](https://gea.esac.esa.int/archive/documentation/GDR4/Gaia_archive/chap_datamodel/sec_dm_variability/ssec_dm_vari_planetary_transit.html), [microlensing](https://gea.esac.esa.int/archive/documentation/GDR4/Gaia_archive/chap_datamodel/sec_dm_variability/ssec_dm_vari_microlensing.html) and [exoplanet candidates](https://gea.esac.esa.int/archive/documentation/GDR4/Gaia_archive/chap_datamodel/sec_dm_performance_verification/ssec_dm_gaia_exoplanet_candidates.html). An astrometric candidate alone gives no transit timing. |
| [VizieR Gaia DR3](https://doi.org/10.26093/cds/vizier.1355) | Fallback for unavailable DR4. Astrometry, G magnitude, color, variability flag and RUWE only. DR4 coverage remains incomplete. Source IDs stay as exact strings with the release identified. |
| [ESO VIRAC2](https://www.eso.org/qi/catalog/show/424) | Near the original VVV bulge and disk footprint, query a 10 arcsecond cone of nonduplicate sources for infrared astrometry, J, H, Ks, Ks scatter and number of epochs. Missing or red Gaia counterparts merit close inspection. The [survey paper](https://doi.org/10.1093/mnras/stae2797) describes the selection and systematics. |
| OGLE bulge | A 10 arcsecond VizieR cone covers published [eclipsing and ellipsoidal binaries](https://cdsarc.cds.unistra.fr/viz-bin/cat/J/AcA/66/405), [RR Lyrae](https://cdsarc.cds.unistra.fr/viz-bin/cat/J/AcA/69/321), [Cepheids](https://cdsarc.cds.unistra.fr/viz-bin/cat/J/AcA/70/101) and [transiting planet candidates](https://cdsarc.cds.unistra.fr/viz-bin/cat/J/AcA/73/127). The Python option `include_ogle=False` disables this supplement. |

The NASA [TAP](https://exoplanetarchive.ipac.caltech.edu/docs/TAP/usingTAP.html) searches use a bounding box enclosing a 30 arcsecond radius, including RA wrap and polar fields. This works on tables without a cone index. Final matching uses spherical distances at the comparison epoch. NASA cache entries expire after one day. Gaia, OGLE and VIRAC2 release snapshots expire after 30 days. A successful query can return no stars in a survey gap. A cached failure never becomes an empty successful lookup.

OGLE checks use a broad Galactic bulge envelope within 20° of the Galactic center in longitude and 15° in latitude. The combined index is limited to 64 records, with one extra row to detect truncation. One additional VizieR lookup requests the period of the closest eligible binary or RR Lyrae within 5 arcseconds. HJD eclipse times and maxima of brightness remain distinct from BJD TDB conjunctions. For double-mode RR Lyrae the first overtone is the primary catalog period in this check. Other nearby reports can have only coordinates and classification. A `variable_alternative` is a known variable close to a candidate brightening. Check the [current OGLE collection](https://ogle.astrouw.edu.pl/main/collections.html) for updated classifications, newly added stars and other variability classes. The published indexes can lag that collection.

## Check historical infrared variability

After a position check, choose **Check VIRAC2 epochs** or use the following command.

```bash
python scripts/roman.py historical "$RUN_ID" "$RESULT_ID"
```

This separate action requests one public identifier from the [ESO VIRAC2 time-series table](https://www.eso.org/qi/catalog/show/429). It does not send the Roman light curve. The worker recomputes the angular separation and requires one eligible VIRAC2 record within 0.3 arcseconds. It refuses ambiguous choices between multiple VIRAC2 records. If one VIRAC2 record and an unpaired Gaia record could both describe the source, the time series can still be checked with `association=ambiguous`. A close record can represent a blend or one of several stars. Check the Roman centroid and difference image independently.

The query has a 15 second timeout and a 4,096 row limit with an additional overflow row. Truncation blocks the scan. The worker uses finite Ks magnitudes with positive errors, zero `phot_flag`, zero `ambiguous_match` and a unique exposure catalog ID. Equal duplicate measurements collapse. Conflicting measurements invalidate the series. The archive's MJD convention is retained. Each noon-to-noon MJD group contributes one inverse-variance mean. The larger of the propagated error and the observed scatter divided by the square root of the group size sets its uncertainty.

At least 20 nights spanning 10 days are needed. A weighted floating-mean [Lomb–Scargle scan](https://docs.astropy.org/en/stable/timeseries/lombscargle.html) covers 0.2–24 cycles per day with six grid samples per nominal resolution element and local peak refinement. Review the spectral window, daily and annual aliases, and periods at half and twice the strongest peak. An eclipsing binary with two dips per orbit often peaks near half the orbital period.

Only the grouped scan has a [Baluev false-alarm estimate](https://doi.org/10.1111/j.1365-2966.2008.12689.x). This estimate assumes independent Gaussian noise for the tested frequency range. It omits survey-wide trial counts and can be misleading for correlated observations, strongly aliased sampling and crowding. The `periodic_lead` screen requires a current response, a formal value at most 0.01, window power below 0.5 at the peak, and positive leave-one-night-out prediction improvement relative to a constant. The prediction check fixes the data-selected frequency. It is a sensitivity diagnostic and provides no independent confirmation. Other outcomes include `inconclusive`, `insufficient_data`, `offline`, `unavailable`, `no_counterpart`, `ambiguous` and `invalid_catalog`.

In Python, call `app.roman.historical.check_history(source, catalogs, cache_dir=path, online=True)`. The result includes `source_id`, `separation_arcsec`, `association`, `samples`, `groups`, `span_days`, `period_hours`, `grouped_fap`, `peaks`, `aliases`, `window_power`, `checks`, `flags` and a private `snapshot`. Each `known_period_matches` entry compares the strongest peak to a prior within 1 arcsecond. Coincidence requires agreement within both 0.1% of the direct, half or double period and one inverse-baseline frequency interval. `delta_seconds` is the measured period minus that trial period. No phase transfer to Roman is assumed. Replay with `check_history(source, catalogs, snapshot=history["snapshot"])` and recover the accepted and grouped plotting vectors with `history_series(history)`.

## Matching assumptions

* Supply ICRS sky positions. When present, `ref_epoch` is a Julian year, `pmra_masyr` is μα cos δ and `pmdec_masyr` is μδ. Without an explicit reference epoch, the input position is assumed to apply at observation. The observation year comes from the signal epoch or the optional Python argument `observed_jyear`. For WFI detections with a known coordinate epoch and no target motion, the comparison uses the actual reference exposure epoch. A gap longer than a year then reduces the association confidence.
* Propagate the tangent vector on the unit sphere. The formal position error bound adds coordinate and accumulated proper-motion standard errors per axis before taking the vector norm. It omits parallax displacement, perspective acceleration, crowding systematics and target WCS error. Inspect large uncertainties and fast movers. For a PS source linked to Gaia, retain both the unpropagated separation and the Gaia-based result. Never join DR3 to DR4 by numeric ID alone.
* The retained field extends to 5 arcseconds. The host radius is 0.3 arcseconds. Position-only reports within 1 arcsecond deserve review. For Gaia and VIRAC2, combine only a unique pair within 0.08 arcseconds after propagation when each motion component agrees within the larger of 3 mas/yr or five combined formal errors. The records remain in the snapshots. Multiple associations are kept apart. These thresholds are screening choices. Crowding and incomplete astrometry can create both missed and spurious associations.
* Compare direct periods and measured-to-catalog ratios of 2, 3, 4, 3/2 and their reciprocals. Use 3 times the combined fractional error, bounded between 0.0005 and 0.005. With a period ratio n/d, compare the epochs modulo the catalog period divided by d. Aliases and isolated transits remain tentative.
* Check individually measured event centers where available. Model-predicted centers do not count as independent timings. A conflict with a measured event or a period discrepancy exceeding five combined errors reduces a direct match to a lead. The result's `compared_signal` identifies the ephemeris used for this check.
* The timing tolerance is the largest of 2 minutes, one-quarter of the measured duration, and three times the combined timing error. Propagate the catalog period error over the elapsed cycles and combine it in quadrature with epoch errors. This ignores covariance, timing variations and model changes. Windows exceeding 0.1 phase are unconstrained. Missing period errors prevent a strong extrapolated match. For a lens peak the floor is 10 minutes, with a width allowance of 5% of FWHM capped at half a day. Anomaly coincidences remain tentative.
* Compare only compatible time conventions. MJD converts to JD in the same scale. Gaia's barycentric epochs use the documented offset of 2455197.5 days and convert from TCB to TDB with ERFA, including the rate correction to durations and periods. An unspecified BJD, HJD or observer JD cannot establish coincidence with BJD TDB. The checks never invent a spacecraft light-time correction.
* Elevated RUWE above 1.4 prompts inspection. It cannot identify a companion by itself. When the operator supplies a stellar radius, the scale of an opaque occulting body is the stellar radius times the square root of the measured depth. This approximation ignores dilution, grazing geometry and limb darkening.
* If both source and neighbor magnitudes are F146 and the dip is in F146, the trial maximum depth from a disappearing neighbor is `1 / (1 + 10**(0.4 * (m_neighbor - m_target)))`. This assumes full, equal throughput and two unblended input magnitudes. Compare with the measured depth minus three formal errors. Missing F146 leaves the test unresolved. No G, J, H or Ks conversion is assumed. Check difference images, PSFs and independent photometry before ruling out contaminants.

## Local event and field catalogs

Use only records you may analyze and retain. Supply one named catalog per local file, with at most 100,000 rows and 32 MiB. A JSON document has `catalog`, optional `retrieved_at` and `reference`, and a `rows` array. Flat UTF-8 CSV and Parquet repeat the catalog metadata on each row. Use a timestamp with a UTC offset for retrieval. Undated snapshots and those over one day old are marked for refresh. A date records retrieval and says nothing about survey completeness.

An illustrative event record follows. Replace it with a permitted report and its actual timestamp.

```csv
catalog,retrieved_at,reference,name,classification,ra_deg,dec_deg,epoch,time_system,epoch_err_days,t_e_days
Example events,2026-12-20T12:00:00Z,Example observing log revision 2,Example-001,microlensing,268.31,-29.27,2461394.2,BJD_TDB,0.01,8.1
```

| Columns | Values |
| --- | --- |
| Required per object | `name`, `classification`, `ra_deg`, `dec_deg`. Use one of `planet`, `candidate`, `false_positive`, `eclipsing_binary`, `microlensing`, `microlensing_anomaly`, `star`, `variable`. |
| Timing | `epoch` in absolute days requires `time_system`. Use `BJD_TDB`, `BJD_TCB`, `BJD_UTC`, `BJD`, `JD_UTC`, `JD_TDB`, `MJD_UTC`, `MJD_TDB`, `HJD`, `HJD_UTC`, `HJD_TDB` or `UNSPECIFIED`. Restore any survey-specific offset from its documentation before use. Optional `period_days`, `period_err_days`, `epoch_err_days`, `duration_hours`, `t_e_days`. |
| Photometry and astrometry | `depth` as a positive fraction, `band`, `f146_mag`, `g_mag`, `ref_epoch`, `pmra_masyr`, `pmdec_masyr`, `ruwe`, `radius_solar`, `logg`. Supply proper motions as a pair with their reference epoch. |
| Identification | `source_id` as text, `host_name`, `method`, `disposition`, `variable_class`, `bibcode`. Give local catalogs distinct names. Local stars are additional sources. Avoid repeating Gaia stars as independent neighbors. |

For offline replay, pass the result's `snapshots` back to `check_catalogs(source, signal, snapshots=snapshots)` from `app.roman.catalogs`. Retain the same source metadata, observation year and search family. The snapshot checksum and original public query are verified. Local evidence includes only the selected cutout and the original catalog fingerprint. A later replay can report older evidence. For a bulk run, supply a local table covering the field instead of one target's query response.

To check a new report immediately, call `check_catalogs(source, signal, cache_dir=path, online=True, refresh=True)`. This bypasses the cache age limit. If the request fails, a retained result is marked `refresh_failed` or `stale`. Explicit replay snapshots take precedence, and `refresh=True` alone never opts into network access.

## Before a claim

Inspect the source papers and independent archives. Search [SciX](https://scixplorer.org/) by sky position, aliases and event IDs, and check [ExoFOP](https://exofop.ipac.caltech.edu/). For lensing, check the current [OGLE Early Warning System](https://ogle.astrouw.edu.pl/ogle4/ews/ews.html) and [KMTNet](https://kmtnet.kasi.re.kr/ulens/) reports. Those services have their own use and publication conditions. The worker does not fetch their light curves. Record the check time, exact report and any priority or permission constraints. Review the event and its anomaly separately.

Credit the underlying papers, the [NASA Exoplanet Archive](https://exoplanetarchive.ipac.caltech.edu/docs/acknowledge.html), [ESA Gaia and DPAC](https://gaia.aip.de/cms/credit/), [VizieR](https://cds.unistra.fr/vizier-org/licences_vizier.html) when used and the [ESO Science Archive Facility](https://doi.org/10.18727/archive/68) when applicable. Follow each provider's current acknowledgments and release requirements. A researcher must decide whether further evidence, collaboration or submission is appropriate.

## Optical eclipse timing

For a single nearby bulge eclipsing binary with a VizieR period and primary eclipse epoch, an optional [OGLE-IV comparison](roman-ogle.md) checks whether the published clock or a forecast from optical seasons predicts the Roman variation. Catalog refresh invalidates the previous association.
