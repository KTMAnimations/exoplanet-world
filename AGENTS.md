<!-- BEGIN:nextjs-agent-rules -->

# This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

## Canonical project and production deployment

Work in this repository. On Kai's laptop the active checkout is
`/Users/kaivaid/exoplanet-world`; `/Users/kaivaid/transitbridge` is an older
checkout to consult read-only when reconciling previous work. Preserve ongoing
local edits rather than copying the old checkout over this project.

Production application code must come from a committed `main` revision in
`KTMAnimations/exoplanet-world`, through the CI-gated **Deploy production**
workflow. Do not deploy uncommitted local source via rsync or rebuild production
from the legacy application directory. Follow `docs/automatic-deployment.md`.
Production is native systemd/PostgreSQL. Frontend artifacts are built in ARM64 CI;
do not recreate a Docker deployment or install per-release npm dependencies on the
server. Reviewed storage retention never deletes runtime observations/results.
Do not enable the first application deployment until desired live-only changes
have been reconciled; mark the initial configuration commit `[skip deploy]`.

Private server environment settings and runtime data are not repository source.
Keep them out of commits and release archives. Privileged deployment-receiver
updates, database changes and emergency recovery require explicit operator
review; a normal code push does not authorize deleting observations or resetting
production data.
