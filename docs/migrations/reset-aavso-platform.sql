-- Destructive account/data reset, only with explicit operator authorization.
-- The operator requested no backup for the October 6, 2026 reset.
-- Stop web, worker and submission services and clear runtime data/work separately.
BEGIN;
CREATE TABLE IF NOT EXISTS aavso_accounts (
  observer_code text PRIMARY KEY,
  user_id uuid NOT NULL UNIQUE REFERENCES users(id)
);
TRUNCATE aavso_accounts, submission_attempts, sessions, auth_codes, jobs, users;
COMMIT;
