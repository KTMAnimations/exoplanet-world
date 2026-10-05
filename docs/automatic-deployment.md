# Automatic production deployment

Push to `main` → existing CI passes → **Deploy production** sends that tested
commit to the server over SSH, builds containers while the old site runs, then
updates changed services and checks `/api/health`. Failed releases restore the
previous container images. Pull requests and failed CI runs never deploy.
Outdated CI completions are ignored if a newer commit is already on `main`.

## Credentials

GitHub repository secrets:

- `DEPLOY_SSH_PRIVATE_KEY`: dedicated deployment key, not your personal/admin key.
- `DEPLOY_SSH_KNOWN_HOSTS`: the verified server SSH host key (host identity pin).

GitHub repository variables:

- `DEPLOY_HOST`: deployment server address.
- `DEPLOY_USER`: SSH account with the restricted deployment command.

Resend, Astrometry.net, session, database and internal service secrets stay in
the server's private `/opt/exoplanet-world/.env`. They are not committed and
are not copied into GitHub just to deploy. New API configuration belongs in
that private file and must be passed to its service by Compose.

The deployment public key in `authorized_keys` is restricted to a root-owned
`/usr/local/sbin/exoplanet-world-deploy` receiver. It has no interactive shell
or port forwarding. The receiver accepts only validated release identifiers
and checksum-verified archives, rejects environment files and runtime data,
and reuses the original database volumes and observation directories.
Changes to the receiver itself require an operator to reinstall the reviewed
`scripts/deploy-release.py`; deployments do not overwrite that privileged file.

## Controls

- Include `[skip deploy]` in a commit message to run CI without deploying.
- In Actions → **Deploy production** → **Run workflow**, leave **verify_only**
  checked to test SSH and packaging without touching the running application.
- Uncheck it to redeploy the current `main` commit after successful CI.
- Deployments are serialized. A release waits up to 30 minutes for active
  uploads, reductions and submissions, then fails visibly instead of knowingly
  interrupting a recorded active job. This is an idle check, not a maintenance
  lock; a new request during the restart window may need retrying.
- A changed submission-service image requires users to sign in to AAVSO again,
  because those browser sessions deliberately live only in memory.
- State is recorded by the `current` symlink under
  `/opt/exoplanet-world-releases`. Old releases/images are retained for recovery;
  review disk use and remove obsolete releases deliberately.
- Compose/Postgres infrastructure changes and database schema rollback require
  operator review. Container rollback does not undo database migrations.

The initial configuration commit intentionally skips deploying because the
working/live application may contain newer work not yet committed to GitHub.
