# Automatic production deployment

The canonical source is `KTMAnimations/exoplanet-world`, branch `main`.
On Kai's laptop, use `/Users/kaivaid/exoplanet-world`; `transitbridge` is a
read-only migration reference, not a production deployment source.

Push to `main` → existing CI passes → **Deploy production** sends that tested
commit to the server over SSH, builds containers while the old site runs, then
updates changed services and checks `/api/health`. Failed releases restore the
previous container images. Pull requests and failed CI runs never deploy.
Outdated CI completions are ignored if a newer commit is already on `main`,
and the commit is checked again before transfer. A newer push during a server
build does not cancel the current deployment; its own successful CI run follows.

## Activation

These files prepare deployment; they do not install server credentials.
GitHub and SSH access must be available to finish the following setup:

1. Reconcile the live-only features you want to keep before the first application
   deployment. The first deployment configuration commit should include
   `[skip deploy]` so it cannot replace the newer live code by accident.
2. Check the server's existing deployment receiver and credentials before
   creating replacements. If absent, install the reviewed receiver as root-owned
   `/usr/local/sbin/exoplanet-world-deploy`. The command is
   `sudo install -o root -g root -m 0755 scripts/deploy-release.py /usr/local/sbin/exoplanet-world-deploy`.
3. Configure a dedicated deployment SSH key. Restrict its authorized key to
   `sudo -n /usr/local/sbin/exoplanet-world-deploy "$SSH_ORIGINAL_COMMAND"`, disable
   interactive shells/forwarding for that key, and permit only this receiver
   in the account's passwordless sudo rule. Pin the independently verified host key.
4. Configure the repository secrets and variables below. Run **Deploy production**
   on `main` with **verify_only** checked after that commit passes CI. This checks
   the key, forced command, checksum and archive without restarting the site.
5. After the desired features are committed, push to `main` normally. Confirm
   successful CI and **Deploy production**, then check the site. The server's
   `/opt/exoplanet-world-releases/current` symlink identifies the deployed commit.

Do not use `rsync` from a dirty checkout or build the application directly from
the old `/opt/exoplanet-world` source directory. That directory retains private
environment/runtime data; new application code is built from release snapshots.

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

The deployment public key in `authorized_keys` must be restricted to a root-owned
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

Use [checkout reconciliation](checkout-reconciliation.md) to choose which
live-only changes to integrate. Source deployment does not migrate or delete
existing scientific records.
