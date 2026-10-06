-- Operator review required. Back up the database before applying.
-- Duplicate observer codes abort this migration; resolve ownership explicitly.
BEGIN;
DO $$
BEGIN
  IF EXISTS (SELECT observer_code FROM users WHERE observer_code IS NOT NULL
             GROUP BY observer_code HAVING count(*) > 1) THEN
    RAISE EXCEPTION 'Multiple legacy users share an observer code. Review and consolidate ownership before migration.';
  END IF;
END $$;
CREATE TABLE IF NOT EXISTS aavso_accounts (
  observer_code text PRIMARY KEY,
  user_id uuid NOT NULL UNIQUE REFERENCES users(id)
);
INSERT INTO aavso_accounts (observer_code, user_id)
SELECT observer_code, id FROM users WHERE observer_code IS NOT NULL
ON CONFLICT (observer_code) DO NOTHING;
-- Existing sessions must sign in through verified AAVSO authentication.
DELETE FROM sessions;
COMMIT;
