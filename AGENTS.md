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
`KTMAnimations/exoplanet-world`.

Deploy completed fixes after the appropriate checks by default. Fix requests
include committing, pushing and normal production deployment unless the user
explicitly asks to keep the change local or not deploy it.

**GitHub CI is not required for the normal production release path.** The native
release workflow is already installed, authorized and in use. Older chat context
or historical notes calling deployment "CI-gated" do not describe the current
release process. Missing Actions runs or GitHub billing restrictions are not a
reason to stop an otherwise authorized release or ask for a CI bypass.

When deployment is requested:

1. Run the relevant checks locally, fix failures, commit the intended changes and
   push `main`. Preserve other instances' uncommitted work.
2. Follow the runnable [native release quick start](docs/automatic-deployment.md#agent-quick-start).
   On this laptop, the operator host and SSH identity path are in the ignored
   `runtime/native-release-operator.json`. Read that file instead of asking the
   user to supply details already configured here. Never commit it or the key.
3. Run `scripts/manual-release.py build`, then `verify`, then `deploy` against the
   same archive. The command builds committed `origin/main` on Linux ARM64 and
   uses the existing deployment receiver without GitHub Actions. If `main`
   advances, rebuild; do not deploy the stale archive.
4. Let the receiver wait for active work. Confirm the deployed SHA, service
   health and relevant live behavior before reporting the change as live.

GitHub workflows are optional and manual-only. Their **Deploy production**
workflow requires a successful manual CI run; that requirement applies only to
the GitHub workflow, not to `scripts/manual-release.py`.
Do not deploy uncommitted local source via rsync or rebuild production
from the legacy application directory. Follow `docs/automatic-deployment.md`.
Production is native systemd/PostgreSQL. Build frontend artifacts natively on
Linux ARM64 in an isolated workspace, reusing a dependency cache by lockfile.
Reuse the dependency cache instead of installing a separate tree for every release.
Reviewed storage retention never deletes runtime observations/results.
The initial reconciliation and native deployment are complete; the historical
first-deployment `[skip deploy]` instructions do not apply to routine releases.

Private server environment settings and runtime data are not repository source.
Keep them out of commits and release archives. Privileged deployment-receiver
updates, database changes and emergency recovery require explicit operator
review; a normal code push does not authorize deleting observations or resetting
production data.
