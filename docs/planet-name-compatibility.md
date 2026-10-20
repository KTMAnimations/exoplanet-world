# Planet names and provider interoperability

Audited 2026-10-20 against NASA's complete `pscomppars` name/host export: **6,451 planets**. The shared snapshot in `src/data/nasa-planet-names.json` records the query and date; it contains no observation or account data. Refresh it with `python3 scripts/audit-planet-names.py --refresh`, then run the Python and JavaScript suites.

If the live identity service fails (including NASA's HTTP 526 certificate error), use this snapshot for exact canonical planet/host matches for up to 30 days. Host matches return all planets, so only a unique host result is autofilled. Unverified aliases remain unresolved. Snapshot results are cached for five minutes to retry the live service promptly; TLS verification stays enabled.

All 6,451 canonical names pass the web and worker designation checks and LCO input validation. A separate live `select distinct pl_name,hostname from ps where tran_flag=1` check returned 4,815 transiting names; every one was present in the composite snapshot. There are zero identity-key collisions in this snapshot. This establishes name compatibility, not the availability of observations, comparison photometry, or transit parameters for every planet. AAVSO, LCO, MicroObservatory and EXOTIC each have narrower data coverage than NASA's confirmed-planet inventory.

## Identity contract

- Preserve the provider's target, FITS `OBJECT`, source filename and original report. Never rewrite provenance merely because another catalog prefers a different name.
- Resolve the selected **planet**, not just its system. Accept aliases only when NASA explicitly attaches them to one planet. Multiple matching planets, absent names and failed lookups remain unresolved; do not choose the first result.
- Use NASA's returned `pl_name` for catalog/scientific queries and its `hostname` for catalog host queries. Suffix removal is a syntax helper, not authoritative host identification.
- Preserve planet suffixes, stellar components, decimal identifiers and coordinate signs. `b` and `c`, host components `A` and `B`, positive and negative declinations, and `.01` and `.02` must not collapse into one identity.
- A host-only FITS name does not establish planet `b`. Reuse an observation's saved full planet designation when its host matches incomplete review settings, preserving complete manual designations. Otherwise keep the host as source metadata and resolve it against NASA's verified planet aliases while the frames load. Autofill a unique planet or recover the saved selection through verified aliases; systems with multiple planets and no existing selection require a choice. An uppercase component `B` is not silently lowercased to planet `b`.
- Formatting normalization may help locate a candidate, but a unique authoritative row or explicit planet alias must verify its identity before scientific use.
- EXOTIC retries reuse the job’s private NASA-verified requested-to-canonical identity for that same planet, including an already verified alias. Invalid records and changed planets require a fresh identity lookup. Only the stable name is reused; the scientific parameter query still goes to NASA.

NASA's [System Aliases service](https://exoplanetarchive.ipac.caltech.edu/docs/sysaliases.html) is the authority for alternate identifiers. HAT-P-10 b and WASP-11 b are discovery aliases of one planet, independently discovered by HATNet and WASP; see the [HATNet discovery paper](https://lweb.cfa.harvard.edu/smgphp/otherworlds/OW/includes/docs/HAT-P-10b_article.pdf), footnote 11. The source spelling `HATP-10 b` must be formatted as `HAT-P-10 b` when querying that alias service.

## Findings and fixes

| Boundary | Finding | Handling |
| --- | --- | --- |
| NASA name validation | 53 confirmed planets use numeric designations (`TOI`, `KOI`, `EPIC`) rather than a spaced letter suffix. | Accept the recorded numeric designation; do not append `b`. Full snapshot tested in both languages. |
| Host derivation | 75 catalog hosts differ from a syntactic planet-name suffix removal. | Coordinate lookups request `hostname` and pass it to finder-chart requests. Preserve the selected planet separately. |
| MicroObservatory | Compact HATP names can be aliases of a differently named canonical planet. | Correct alias-service spelling and verify the returned planet alias. Original filenames and import metadata stay intact. |
| FITS settings | Host-only names and uppercase stellar components were turned into assumed planet `b`. Removing that assumption initially left even unique hosts such as WASP-52 waiting for manual input. | Carry an observation's existing full planet designation into matching host-only review settings, including saved incomplete drafts. Otherwise resolve the source host through NASA's verified aliases: a unique planet autofills and enables automatic solving; multiple planets require a choice. Manual full designations, different hosts and other settings are preserved. Legacy header autofill is refreshed in memory under settings version 2. |
| LCO search | Exact `OBJECT` text can differ from the user's catalog name. Apostrophes were rejected; uppercase stellar components could be stripped as planet suffixes. | Accept canonical-name punctuation, preserve components/signs, and try NASA-verified host aliases when the original search has no runs. Pin the successful provider query for import revalidation. |
| Archive reimport warnings | Spelling-only matching missed submissions made under another alias and stripped coordinate signs. | Compare NASA-verified planet aliases on the same UTC observation dates. Explicit planet suffixes stay distinct. Alias-check failure requires confirmation before importing, rather than implying that no previous submission exists. |
| AAVSO receipt recovery | Host spelling filters could hide a submitted report stored under a different alias. | Search only the signed-in observer’s records and verify the exact original report bytes. Never infer a receipt from a planet name. |
| Gallery search | A displayed canonical name was invisible when searching its discovery alias. | Debounced verified alias lookup supplements ordinary text/observer search. A catalog outage leaves text search usable. |
| Transit-model catalog | Composite-parameter lookup handled spelling variants but not independently named aliases. | Resolve an absent direct name to its verified canonical name, query that row, and cache the verified requested-to-canonical mapping. Per-run verified identity metadata keeps saved fitted results usable under their original source alias without a network lookup. |
| Report refit | Stellar lookup required an exact original report name and accepted the first of multiple rows. | Resolve verified aliases on a missing row; require a unique stellar row. Preserve the original report. |
| EXOTIC boundary | Its own punctuation-only planet dictionary misses aliases and does not escape apostrophes in named queries. | Verify/canonicalize named queries before EXOTIC consumes them and escape SQL literals. Retain the pinned PS parameter selection; do not substitute composite parameters into EXOTIC. Missing transit parameters fail explicitly instead of entering an interactive name prompt. |

## Target overlay and comparison catalogs

A WCS solution maps sky coordinates to pixels. It does not, by itself, identify which image source is the selected planet's host. The target marker therefore requires independently verified target coordinates plus the matching frame/review WCS.

Target identification runs before comparison-chart lookup. Once verified, it is published while `catalog_state` is still `pending`, adopted by the FITS viewer, and retained when the comparison request fails or retries. Catalog unavailability cannot hide an existing verified target. No marker is invented from approximate pointing, an arbitrary central pixel, or another planet in the same system. A verified target outside the field is also distinct from a failed coordinate lookup.

The HATP-10 issue had two causes: the alias service did not accept the compact prefix, and the previous two-second independent target budget was too short for a direct lookup, alias lookup, and canonical-coordinate lookup. The normalized request succeeded against NASA's live service as WASP-11 b; the independent target budget is now eight seconds. The live AAVSO request remained unavailable during the audit, while NASA coordinates were successfully returned; target-only overlay remains valid in that case.

## Limits and recovery

- NASA canonical-name coverage is regression-tested against the full dated snapshot. Every possible alias spelling and every external service response is not exhaustively enumerated; runtime alias verification handles catalogs beyond the fixture and refuses unverified matches.
- LCO alias fallback has a 30-second search budget and normal pagination/frame bounds. It reports truncation if it cannot complete; it never represents a partial sequence as a complete import. It does not merge different telescopes, filters, requests, nights or source-frame identities.
- Duplicate submission matching is a warning based on observer-owned target/date records. It is not proof of identical source frames. Exact archive overlap continues to use original source-frame identities and telescope identity.
- Submitted-report recovery still verifies the exact uploaded report inside the AAVSO attachment; aliases never substitute for that evidence. This receipt path searches only the signed-in observer’s records without a host-spelling filter, then verifies exact report content. Its existing pagination/record limits still apply.
- Identity caches contain verified positive results, coalesce concurrent reads and bound NASA concurrency. Failed identity checks are not cached as successful matches. Original observation/result storage is untouched.

## Validation

The isolated naming revision passed `npm run check` (259 JavaScript tests, lint, TypeScript and production build), 374 worker unit tests, and 98 submission unit tests with the pinned submission dependencies and Playwright 1.63.0. Separate regressions cover verified target overlays during pending, failed and partial comparison catalogs; HATP/WASP aliases; numeric planet designations; canonical host differences; signed coordinates; multiple planets and stellar components; alias-based duplicate warnings; exact-report receipt recovery; and saved-fit availability under a verified source alias.

Live NASA requests reproduced the original HATP-10 failure and verified its corrected WASP-11 resolution. Live AAVSO comparison lookup was unavailable during the audit. Exhaustive live observation retrieval or reduction of all catalog planets was not performed and is not implied by namespace validation.
