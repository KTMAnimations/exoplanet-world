# Checkout reconciliation

This is a historical integration record from October 2026. Native production
deployment is now operational. Its old CI-gated, first-activation and
`[skip deploy]` instructions below are historical; use the current
[native release instructions](automatic-deployment.md#agent-quick-start), which
do not require GitHub CI.

Use `/Users/kaivaid/exoplanet-world` as the active project. The older
`transitbridge` checkout has uncommitted work that was deployed directly, while
this checkout has newer commits and a separate local selection workflow.
The compatible features below are now integrated into this checkout without
replacing the working tree or changing the pinned EXOTIC version. The older
checkout remains unchanged. The current selection workflow and its pending
local edits were preserved.

## Integrated changes

| Change in the older checkout | Main source files | Integration decision |
| --- | --- | --- |
| CCDProc master bias, exposure-scaled dark and normalized-flat reference calibration | `services/worker/app/calibration.py`, `src/components/reference-aids.tsx`, `src/lib/reference-aids.ts` | Add as an optional preview tool. Preserve the original EXOTIC inputs and show missing/mismatched calibration types. |
| Private Astrometry.net upload, real queue/status, cancellation, retry and WCS catalog guides | `services/worker/app/astrometry.py`, `src/app/api/jobs/[id]/selection/[aid]/route.ts`, `services/worker/tests/test_reference_api.py` | Added using a server-only API key or a transient user key. Adapted reference/revision and catalog inputs to this project's selection API. |
| FITS pixel viewer with contrast, histogram, zoom, inversion, intensity scales and explicit pixel orientation | `src/components/fits-frame-viewer.tsx`, `src/lib/fits-display.ts`, `src/lib/frame-preview-cache.ts` | Replace or extend the current PNG viewer without replacing the surrounding selection workflow. Port its coordinate and cache tests. |
| Separate frame list and advisory image flags | `src/components/frame-review.tsx`, `services/worker/app/preview.py` | Restore a separate exclusion tab with all/flagged/excluded views and explicit bulk exclusion/restore. Port constant/mostly-identical pixel checks; the older detector saturation helpers are unavailable in pinned EXOTIC 4.3.1. Preserve time ordering and byte-exact input staging. |
| Native EXOTIC result selection, quality parsing and log progress | `services/worker/app/runner.py`, `services/worker/app/store.py` and their tests | Merge the fixes relevant to the chosen EXOTIC version. Do not accidentally display a comparison-star diagnostic fit as the target result. |
| Public archive reads original scientific attachments and attributes observer codes | `src/lib/aavso-archive.ts`, `src/lib/gallery-server.ts`, `src/lib/gallery.ts`, gallery routes/tests | Integrate the native-output and privacy handling. Label imported records separately; do not recreate a missing original graph by refitting it. |
| CI-gated, commit-addressed deployment with health checks and image rollback | `.github/workflows/deploy.yml`, `scripts/deploy-release.py`, `scripts/test-deploy-release.py` | Added to this checkout independently of the application merge. Finish remote activation before calling it operational. |

Calibration and plate-solving hooks also touch worker `main.py`, `models.py`,
`preview.py`, `requirements.txt`, web `src/lib/worker.ts`, selection components,
CSS, Compose and `.env.example`. Those hooks now use the canonical review API.
The Astrometry.net key belongs only in the private worker environment.

## Contract and version decisions

This project's `ObservationSelection` / `ReductionSelection` implementation
now separates batch frame review from stars and user-confirmed metadata, using
the existing time-ordered reference selection. The older implementation also separates frame review and star selection,
uses JSON pixel previews rather than PNG endpoints, and has different request
fields and saved review revisions. The current `/frames/[index]` route returns
JSON pixels and display metadata for the FITS viewer. The unused PNG endpoint
and embedded PNG payload were removed after the viewer migration.
Optional tools use the review revision and selected first-retained reference;
they do not save exclusions or alter the manual reduction request.

The older worker pins an audited upstream EXOTIC commit and calls the NASA
notebook initialization helper instead of constructing its own settings. This
project uses `exotic==4.3.1` and explicit observation settings. Moving to the
notebook helper is a pipeline/version change, not a preview enhancement. Review
the dependency pin, CLI arguments, metadata behavior and native output paths
together, then run a real-data comparison before production deployment.

The older protocol manifest records ZIP/configuration/output hashes. That
provenance is useful, but its submission/gallery checks require one exact
upstream commit and reject or hide runs without that manifest. Do not enable
those strict checks until existing legitimate records have a compatibility
policy; absence of the new manifest alone does not establish bad science.

## Do not carry over automatically

- `.env`, API keys, passwords, session cookies, runtime directories, uploaded ZIPs,
  job databases, private logs, browser-control output or generated build files.
- `scripts/quarantine-legacy-runs.py` as a deployment step. It moves/removes
  specific historical jobs and needs a separate operator audit and authorization.
- A refitted archive graph presented as the original submitted graph, sample
  data presented as a user contribution, or raw configuration/log files in the
  public gallery. Public scientific outputs also need a privacy check.
- Old dashboard/CSS/branding files wholesale, or deletion of this project's
  tests. Preserve the current design and port only the necessary feature hooks.
- Preview calibration as EXOTIC input, automatic acceptance of catalog markers,
  or plate-solving success as a prerequisite for a manual EXOTIC run.

Native AAVSO login, upload removal and reduction cancellation are already in
both checkouts' shared commit history; they are not missing features to re-add.

## Deployment handoff

Commit the deployment configuration with `[skip deploy]` first. Merge the desired
application features into this checkout and run the relevant tests. Only then
allow a normal tested `main` push to replace the live application. The first
release must not silently discard the live calibration/plate-solving tools.

## Verification and remaining activation

Local verification on October 5, 2026: production web build/lint and 29 JavaScript
tests passed; 49 worker tests passed, with eight CCDProc calibration tests skipped
because its dependency is unavailable locally; 25 submission tests and ten
deployment-receiver tests passed. CI installs the pinned scientific dependencies
and explicitly checks CCDProc/EXOTIC imports before running the full worker suite.
Unit-test FITS fixtures live only in temporary directories, not the public gallery.

GitHub/SSH access, Docker access, dependency downloads and local listening ports
were blocked in this session. No source was pushed or deployed, no production
jobs were changed, and no AAVSO submissions were made. Browser verification and
a real-data integration run remain pending. The deployment receiver, restricted
SSH key and GitHub secrets must be configured and verified before push-to-deploy
is operational; follow `automatic-deployment.md`.
