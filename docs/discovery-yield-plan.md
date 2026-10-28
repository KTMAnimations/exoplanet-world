# Discovery yield experiments

Baseline: `2c4e8a57fddbd03e60db484fb92d006c87fe6660` (28 October 2026).
The purpose is to increase recoverable, scientifically reviewable **new signals**
per fixed compute and review budget. Job counts, aliases and repeated processing
are not discoveries. No experiment below establishes a planet probability.

## Work and acceptance criteria

1. Investigation completion: preserve immutable scientific evidence, refresh
   external dependencies independently, and provide one cumulative signal dossier
   with explicit unresolved questions. Replay retained real investigations and
   service failures. Never convert unavailable catalogs or unresolved sources to
   clear. Demonstrate less repeated work or additional verified catalog coverage.
2. Full-history search: retain the original reference and bounded search, then
   test an additional search using otherwise omitted observations. Include
   separated sectors and weak repeated events. Require recovered additional
   physical injections, unchanged original evidence and no unexplained increases
   in labelled false-positive or structured-control alerts. Increasing a period
   bound alone is not qualification.
3. Correlated noise and multiple planets: compare simultaneous signal/noise
   fitting and companion handling on identical real photons and injected systems.
   Keep scope restrictions until a disjoint population supports expansion.
4. Target allocation and alternative extraction: replay scheduling under a fixed
   budget, including missing metadata and exploration. Compare extracted flux
   only on matched stars/observations; alternate products share the same photons.
   A proxy ordering improvement cannot be advertised as measured planet yield.
5. Qualification: record source/input/scorer hashes, missing inputs, eligibility,
   failures, gained/lost references, runtime and separate pipeline cohorts.
   Historical inspected corpora are regression/development data. Freeze changes
   before a new host-disjoint test; do not tune on test outcomes.

Detector changes that increase control/false-positive alerts without adequate
qualification remain experiments and are not enabled in automatic production.
Operational changes must preserve scientific classifications and all retained
observations. Independent collaboration and new telescope observations cannot be
manufactured by software; dossiers must state precisely which evidence is needed.

## Release

Run relevant worker checks and paired scientific benchmarks; record all attempted
changes, including rejected alternatives. Commit only intended files, reconcile
with current `main`, then use the native build/verify/deploy sequence and verify
the live revision and behavior. No privileged receiver or database changes.
