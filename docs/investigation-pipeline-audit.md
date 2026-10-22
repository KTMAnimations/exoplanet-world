# Investigation recovery audit — 2026-10-22

The production CTOI download returned HTTP 503 and an **ExoFOP temporary
maintenance** page. TOI lookup recovered through the existing NASA mirror;
that mirror does not cover CTOIs. A failed CTOI lookup must remain incomplete.

## Corrections

- Retain the provider, HTTP status and maintenance reason. Honor `Retry-After`
  and share increasing catalog backoff (one to six hours) across workers.
- A completed investigation waiting only on remote catalogs no longer exhausts
  the three-attempt processing limit. Technical failures remain bounded. Existing
  incomplete reports get one attempt under the repaired pipeline.
- Explicit retry can refresh failed catalog, publication-index and TIC-service
  caches after a shared one-minute cooldown. Successful snapshots are reused.
- Keep the last completed report, figures and export visible while a retry runs.
  Display the current attempt's progress separately from the saved evidence.
- Refresh missing stellar inputs and re-evaluate retained photometry when inputs
  or the vetting version change. Carry repaired results into subsequent retries;
  do not repeat the period search or successful source-image checks.
- New source evidence clears obsolete backoff and updates the displayed period.
  Reused source evidence must match the source hash and candidate rank.
- Break figure hard links before rendering updated checks. Original search
  results and figures remain immutable.

## Verification

Regression coverage includes outages/recovery, shared cooldowns, stale positive
matches, repeated retry clicks, exhausted legacy reports, new evidence during a
wait, private-account isolation, report persistence and immutable originals.

```sh
PYTHONPATH=services/worker python -m pytest \
  services/worker/tests/test_discovery*.py \
  services/worker/tests/test_investigations.py -q
```

A local replay of production TIC 140284353 evidence completed in 27.7 seconds
with live catalog requests. Original files retained identical hashes. Its
59.2 MiB export passed ZIP integrity checks and included photometry, images,
catalog snapshots, scientific source code and the report. Browser checks covered
the maintenance/retry transition, retained source figure and export link, and a
390-pixel viewport without overflow or JavaScript errors.

## Remaining scientific dependencies

The fresh TIC lookup still lacks this target's temperature, mass, radius and
surface gravity. Dependent tests remain incomplete; no substitute stellar
properties are invented. ExoFOP maintenance remains an external dependency.
The investigation adapter checks RAVEN applicability and exports its inputs; it
does not run RAVEN or claim planet validation. The tested sector-107 product is
outside that adapter's supported RAVEN data range.
