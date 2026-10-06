# Production checklist

The native systemd/PostgreSQL deployment is described in [automatic deployment](automatic-deployment.md).

## Required configuration

- Serve the web service behind HTTPS and set `NEXT_PUBLIC_APP_URL` to that exact origin.
- Generate separate high-entropy session, worker, submission, and database secrets.
- Disable local login codes and configure a verified Resend sender.
- Keep Postgres, the worker, and the submission service off the public network; expose only the web service.
- Set reverse-proxy upload and request timeouts above the configured ZIP size and EXOTIC run time.
- Rate-limit the sign-in-code and upload endpoints at the reverse proxy.
- Back up native PostgreSQL and both runtime storage directories.
- Add retention rules for raw FITS archives and document them for participants.

## AAVSO submission

- Require HTTPS for the connected AAVSO browser.
- Never enable request-body or browser trace logging on the submission route.
- Preserve systemd filesystem write restrictions, unprivileged service users, per-user browser isolation, and single-submission concurrency.
- Re-test the Auth0 return, site/equipment mapping, and receipt detection whenever AAVSO changes its login or Exosite form.
- Treat `uncertain` attempts as possible submissions and reconcile them in AAVSO before allowing a retry.

## Operations

- Monitor `/api/health` and worker disk consumption.
- Keep the daily release/log-retention timer enabled; never auto-delete scientific records to reclaim build storage.
- Keep worker concurrency at one until CPU and memory behavior is measured on the deployment host.
- Review every first-time target result before submission; a completed numerical fit is not by itself a scientific quality pass.
- Show EXOTIC's measurements directly; the wrapper does not add scientific quality thresholds.
- Preserve checksums, `inits.json`, EXOTIC logs, outputs, and the AAVSO receipt for reproducibility.
