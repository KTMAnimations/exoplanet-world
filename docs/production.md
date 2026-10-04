# Production checklist

The Compose stack is a complete single-host deployment. It is appropriate for a controlled pilot once these settings are applied.

## Required configuration

- Serve the web container behind HTTPS and set `NEXT_PUBLIC_APP_URL` to that exact origin.
- Generate separate high-entropy session, worker, submission, and database secrets.
- Disable local login codes and configure a verified Resend sender.
- Keep Postgres, the worker, and the submission service off the public network; expose only the web service.
- Set reverse-proxy upload and request timeouts above the configured ZIP size and EXOTIC run time.
- Rate-limit the sign-in-code and upload endpoints at the reverse proxy.
- Back up the Postgres volume and both runtime storage directories.
- Add retention rules for raw FITS archives and document them for participants.

## AAVSO submission

- Require HTTPS before accepting AAVSO credentials.
- Never enable request-body or browser trace logging on the submission route.
- Preserve the read-only artifact mount, read-only container filesystem, process limits, and single-browser concurrency.
- Re-test the Auth0 return, site/equipment mapping, and receipt detection whenever AAVSO changes its login or Exosite form.
- Treat `uncertain` attempts as possible submissions and reconcile them in AAVSO before allowing a retry.

## Operations

- Monitor `/api/health` and worker disk consumption.
- Keep worker concurrency at one until CPU and memory behavior is measured on the deployment host.
- Review every first-time target result before submission; a completed numerical fit is not by itself a scientific quality pass.
- Keep the radius-ratio uncertainty gate enabled; noisy Exoplanet Watch data can move the point estimate while remaining statistically consistent with the published prior.
- Preserve checksums, `inits.json`, EXOTIC logs, outputs, and the AAVSO receipt for reproducibility.
