# Planet names and provider interoperability

`src/data/nasa-planet-names.json` is a snapshot of NASA's `pscomppars` name and host export (6,451 planets, query and date inside). It holds no observation or account data. Refresh it, then run the Python and JavaScript suites:

    python3 scripts/audit-planet-names.py --refresh

If NASA's identity service fails (including HTTP 526), the snapshot answers exact canonical planet and host matches for up to 30 days. Host matches return all planets, so only a unique host autofills. Aliases stay unresolved. Snapshot results are cached five minutes so the live service is retried soon. TLS verification stays on.

Every snapshot name passes the web and worker designation checks and LCO input validation, with no identity-key collisions. That is name compatibility only. It says nothing about data coverage at AAVSO, LCO, MicroObservatory or EXOTIC.

## Rules

- Keep the provider's target, FITS `OBJECT`, filename and original report as they are.
- Resolve the selected planet, not the system. Accept an alias only when NASA attaches it to one planet. Multiple matches, no match and failed lookups stay unresolved. Never take the first result.
- Query NASA with its `pl_name` for planets and its `hostname` for hosts. Stripping a suffix is a syntax helper only.
- Keep planet suffixes, stellar components, decimal identifiers and coordinate signs. `b` and `c`, `A` and `B`, `+` and `-` declinations, `.01` and `.02` stay distinct.
- A host-only FITS name does not mean planet `b`. Reuse the observation's saved full designation if the host matches. Otherwise resolve through NASA aliases: a unique planet autofills, several need a choice. An uppercase `B` is never lowercased to planet `b`.
- Normalization may find a candidate, but a unique NASA row or explicit alias must verify it before scientific use.
- EXOTIC retries reuse the job's verified requested-to-canonical name. Invalid records and changed planets trigger a new lookup. Parameters are still fetched from NASA.

Aliases come from NASA's [System Aliases service](https://exoplanetarchive.ipac.caltech.edu/docs/sysaliases.html). The compact spelling `HATP-10 b` must be sent as `HAT-P-10 b`. That planet is also WASP-11 b.

## Where names matter

- Numeric designations (`TOI`, `KOI`, `EPIC`, 53 planets) have no letter suffix. Accept them as recorded.
- 75 hosts differ from the planet name minus its suffix. Coordinate lookups request `hostname` and pass it to finder charts.
- MicroObservatory compact `HATP` names are checked against the alias service. Filenames and import metadata stay intact.
- LCO search tries NASA host aliases when the exact `OBJECT` finds no runs, and pins the successful query for revalidation. It accepts apostrophes and keeps components and signs. The search has a 30 second budget and reports truncation, never a partial import as complete. It does not merge telescopes, filters, requests, nights or frame identities.
- Archive reimport warnings compare verified aliases on the same UTC dates. If the alias check fails, the user must confirm. This is a warning, not proof of identical frames; exact overlap still uses source-frame identity.
- AAVSO receipt recovery searches only the signed-in observer's records, then verifies the exact report bytes. A planet name alone never counts as a receipt.
- Gallery search adds a debounced alias lookup to text search. A catalog outage leaves text search working.
- The transit-model catalog resolves a missing direct name to its canonical name and caches the mapping. Saved fits stay usable under their source alias.
- Report refit needs a unique stellar row, resolving aliases when a row is missing.
- EXOTIC: named queries are verified and canonicalized first, with SQL literals escaped. EXOTIC keeps its pinned PS parameter selection. Missing transit parameters fail with an error instead of an interactive prompt.

## Target overlay

A WCS maps sky to pixels but does not say which source is the host. The marker needs verified target coordinates plus the matching frame WCS. Target lookup runs before the comparison lookup, is published while `catalog_state` is `pending`, and survives comparison failures. Nothing is drawn from approximate pointing, a central pixel or another planet. A verified target outside the field differs from a failed lookup. The independent target lookup budget is eight seconds, enough for a direct lookup, alias lookup and coordinate lookup.

## Limits

- Not every alias spelling is tested. Runtime verification handles names beyond the snapshot and rejects unverified matches.
- Identity caches hold verified positives only, coalesce concurrent reads and bound NASA concurrency.
