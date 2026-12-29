# Production checklist

Releases: [automatic deployment](automatic-deployment.md). Settings and secrets are listed in `.env.example`.

## Configuration

- Serve the web service over HTTPS and set `NEXT_PUBLIC_APP_URL` to that origin.
- Use independent random values for `EXOPLANET_WORLD_SESSION_SECRET`, `EXOPLANET_WORLD_WORKER_TOKEN`, `EXOPLANET_WORLD_SUBMISSION_TOKEN` and `EXOPLANET_WORLD_POSTGRES_PASSWORD`.
- Expose only the web service. Postgres, the worker and the submission service stay on loopback.
- Set proxy upload and request timeouts above the ZIP size limit and EXOTIC run time. Rate-limit AAVSO sign-in and uploads at the proxy.
- Back up PostgreSQL and `runtime/`.
- The database and its user are both `exoplanet_world`. `DATABASE_URL` picks the database.

## Submission

- Never enable request-body or browser trace logging on the submission route.
- Keep the systemd write restrictions, unprivileged users and per-user browser isolation.
- Re-test the Auth0 return, site and equipment mapping and receipt detection when AAVSO changes its login or Exosite form.
- Treat `uncertain` attempts as possible submissions. Reconcile in AAVSO before a retry.

## Operations

- Monitor `/api/health` and disk use.
- Keep the daily maintenance timer on. Never delete scientific records to free space.
- Keep worker concurrency at 1 until memory and CPU are measured.
- Keep checksums, `inits.json`, EXOTIC logs and the AAVSO receipt for each submission.
