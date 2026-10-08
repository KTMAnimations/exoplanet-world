# AAVSO setup audit — 2026-10-08

## Confirmed cause

The reported site mismatch occurs during account setup, before an EXOTIC report
is uploaded. A read-only inspection of the signed-in AAVSO v2 portal found a saved
MicroObservatory site with latitude 31.68, longitude -110.88 and altitude 1268 m,
exactly matching the latest observation's persisted setup.

The portal's `Select Site` options contain paths such as
`/v2/accounts/settings/sites/<id>/`, and their change handler navigates to those
paths. `existing_entries()` accepted only numeric option values. It therefore
discarded every saved site, including a site just created successfully. The
subsequent empty search produced a false coordinate-mismatch message. The same
parser was used for equipment.

This defect was introduced in `e95fe52` when the integration switched to the
inline settings forms. The earlier tests supplied numeric option values and
mocked form loading/saving. They did not exercise the actual navigation values
or persisted records. The October 7 audit did not have access to the signed-in
portal and did not establish this live cause.

## Related defects and corrections

- Keep each option's navigation value separately from its numeric record ID.
  Select using the original value; return numeric IDs for Exosite. Accept only
  recognized AAVSO settings paths or numeric IDs. Unknown formats stop with a
  selector-format error instead of silently appearing to contain no records.
- Wait for pending setup requests before reading the form. A browser regression
  reproduced an execution-context error when a dropdown replaced the document
  while the automation was reading it. Only that transient navigation error is
  retried, within the existing bounded wait.
- The current equipment form registers equipment independently of observing
  sites. It offers no separate site, detector dimensions, pixel size or filter
  controls. Requiring those controls was an incorrect assumption in the previous
  audit. Exosite selects the verified site and equipment separately at upload.
- Fill and verify structured geometry/filter fields when available. Otherwise,
  persist and verify the existing generated geometry/filter description in
  Comments. Missing or conflicting saved descriptions prevent reuse. Existing
  records are not rewritten. Prefer the portal's Exoplanet observing type.
- Phrase failed save/reload verification as a failure to confirm the site,
  rather than asserting that the user's account coordinates are wrong.

Coordinate tolerances, reviewed observation values, instrument specifications,
EXOTIC inputs and scientific output files are unchanged by this correction.

## Validation and limits

Browser regressions use sanitized forms based on the inspected portal, with
requests intercepted and synthetic records held in memory. They cover URL-valued
options, navigation between different sites, existing-record reuse without any
save, creation followed by reload, repeat preparation without duplicates, and
rejection of missing/conflicting detector/filter descriptions. CI now installs
Chromium so these regressions run alongside the submission-service unit tests.
All 70 submission-service tests and Python compilation passed locally.

The live account inspection was read-only. No AAVSO settings were saved or deleted
and no scientific observation was submitted during this audit. An actual upload
and receipt have not been verified for the corrected code.

## Human verification and receipt confirmation

AAVSO CAPTCHA/MFA/WAF pages now pause automation in its existing browser context.
The owner sees a private, uncached live screenshot and can click, drag, enter a
code, scroll, and resume after completing the check. The server accepts these
inputs only during the pause, checks ownership on every request, masks password
inputs in screenshots, and refuses to resume while the challenge remains. No
CAPTCHA-solving service is involved. Cancellation or the 15-minute human deadline
ends the operation; an upload already started remains uncertain.

Submission now runs as a bounded background service task, with a unique attempt
ID and short polling requests. Completed outcomes survive process restarts in
private files, without credentials or report contents. Only the matching attempt
can update the owned job. These changes require no database migration or receiver
updates.

Exosite search uses the connected observer code and report's star name. Candidate
record ZIPs must contain the original AAVSO report with identical headers and
measurements; only UTF-8 BOM and CRLF transport differences are normalized for the
comparison. Row labels, rounded derived time series, or another observer's record
cannot confirm a run. Search is bounded to five pages and forty candidate records.
A failed or delayed search leaves the outcome uncertain; it does not authorize a
retry. Existing uncertain attempts can use **Check AAVSO** without submitting
again. The same exact-report check runs before any new upload and after AAVSO's
response to avoid duplicates and recover missing receipts.

The inspected RVBA K2-31 b record 18650 contains an original report whose SHA-256
matches runtime job `9fea29c7-606f-4a8d-8832-497894d76375` byte for byte. This was a
read-only verification of an existing record, not an additional scientific upload.

Local validation: 84 submission-service tests, 116 web tests, lint, Python
compilation and the Next.js production build passed. A synthetic browser check
also verified scaled click coordinates, code entry, mobile page width and zoom.
External CAPTCHA solving and scientific uploads were not part of validation.
