# AAVSO account migration

This change replaces email-code authentication with verified AAVSO sign-in.
The verified observer code is the canonical identity. NASA checkout email is
independent: ZIPs obtained using different emails belong to the AAVSO account
signed in when they are uploaded.

The Submitted tab uses the owner's jobs, while the separate public Gallery
continues to show public contributions. Imported Gallery records do not become
private account jobs merely because the observer code matches.

## Operator review before deployment

The repository's AGENTS.md requires explicit operator review for database changes.
The migration is prepared in `docs/migrations/aavso-accounts.sql`; it has not been
applied. Deploy this change only after the migration is reviewed and applied,
and deploy the submission service and web application together (the web login
uses the new internal `/connections/{token}/claim` endpoint).

1. Back up the database and review existing `users.observer_code` attribution.
2. Identify users with missing observer codes and multiple users sharing a code.
   The migration aborts for duplicate codes rather than selecting an owner.
3. For duplicates, explicitly review the canonical user and each observation's
   ownership before changing `jobs.user_id` or `submission_attempts.user_id`.
   Do not delete observations or users. Unlinked email accounts remain preserved;
   their jobs need a reviewed ownership assignment before AAVSO login can see them.
4. Apply the reviewed SQL. It creates the unique code-to-user mapping and expires
   legacy application sessions. It preserves existing user IDs and observations.
5. Deploy the tested, committed main revision using the
   [native release command](automatic-deployment.md#agent-quick-start); GitHub CI
   is not required for that release path.
6. Verify two AAVSO accounts remain isolated, previously linked jobs remain
   visible, multiple NASA checkout emails work under one account, and reconnect
   refuses a different AAVSO observer code.

New accounts retain an internal placeholder in the legacy `users.email` column
for compatibility. That placeholder is not a contact address and is never sent
mail; account UI identifies the user by observer code. Passwords are used only
by the private authentication service and are not stored in the database.

## Explicitly authorized fresh-platform reset

On October 6, 2026, the operator authorized deleting all accounts and observation
runtime data without a backup. For this reset, apply
`docs/migrations/reset-aavso-platform.sql` with the application services stopped,
then clear the contents of `/opt/exoplanet-world/runtime/data` and `runtime/work`.
Keep the private `.env`, deployment receiver, application releases and PostgreSQL
infrastructure. Deploy the tested AAVSO revision through the
[native release command](automatic-deployment.md#agent-quick-start).
This alternative creates an empty `aavso_accounts` mapping; it does not transfer
legacy account ownership. New users sign in with AAVSO and upload fresh data.
