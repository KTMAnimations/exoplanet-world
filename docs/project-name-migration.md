# Project naming

Exoplanet World uses `EXOPLANET_WORLD_*` configuration names and emits
`EXOPLANET_WORLD_STAGE:` progress records. Current examples, development
commands, browser workers and desktop helpers use those names.

Each setting first reads its current name and falls back to the corresponding
`EXORELAY_*` name only when the current name is absent. An explicitly empty
current value remains empty, including secrets. Existing private service
configuration works without edits. To rename private settings later, retain
their exact values: changing a secret also changes signatures or encryption keys.

New sign-ins use `exoplanet_world_session`; private workspace unlocks use
`exoplanet_world_discovery`. Existing cookies remain readable. Current cookies
take precedence, and signing in, unlocking or logging out clears the matching
legacy cookie. Existing saved session rows, encrypted credentials, observations,
results and local helper data stay in their original locations.

Workers read both progress prefixes so older logs and a running older reduction
remain understandable. The desktop helper adopts a matching legacy dependency
stamp without reinstalling its scientific environment.

The existing production PostgreSQL database/user and historical migration
resources retain their physical names. `DATABASE_URL` selects the database;
changing the project namespace does not require a database rename. Renaming
those resources or installing privileged host/receiver changes is a separate
operator-reviewed operation under [AGENTS.md](../AGENTS.md). This migration does
not perform those operations or edit private server configuration.

Legacy spellings remain intentionally in compatibility readers, regression
fixtures, historical audit records and the original host/database recovery tools.
