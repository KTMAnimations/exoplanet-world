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
