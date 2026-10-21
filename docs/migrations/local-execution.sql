-- Operator-reviewed, additive migration. Apply before enabling local execution.
-- This migration deliberately does not run from application startup.
BEGIN;
CREATE TABLE IF NOT EXISTS local_devices (
  id uuid PRIMARY KEY,
  token_hash text NOT NULL UNIQUE,
  code_hash text UNIQUE,
  user_id uuid REFERENCES users(id) ON DELETE CASCADE,
  name text NOT NULL,
  port integer NOT NULL CHECK (port BETWEEN 1024 AND 65535),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  revoked_at timestamptz
);
CREATE INDEX IF NOT EXISTS local_devices_owner_idx ON local_devices(user_id);
CREATE TABLE IF NOT EXISTS local_job_tombstones (
  job_id uuid PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  deleted_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS execution jsonb;
CREATE INDEX IF NOT EXISTS local_jobs_device_idx ON jobs ((execution->>'deviceId')) WHERE execution->>'kind' = 'local';
COMMIT;
