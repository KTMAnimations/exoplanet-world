import { Pool, type QueryResultRow } from "pg";

declare global {
  var __exoRelayPool: Pool | undefined;
  var __exoRelaySchemaReady: Promise<void> | undefined;
}

function databaseUrl() {
  const value = process.env.DATABASE_URL;
  if (!value) throw new Error("DATABASE_URL is not configured.");
  return value;
}

function pool() {
  if (global.__exoRelayPool) return global.__exoRelayPool;
  const instance = new Pool({
    connectionString: databaseUrl(),
    max: Number(process.env.EXORELAY_DATABASE_POOL_SIZE ?? 8),
  });
  global.__exoRelayPool = instance;
  return instance;
}

export function ensureSchema() {
  if (!global.__exoRelaySchemaReady) {
    global.__exoRelaySchemaReady = pool()
      .query(`
        CREATE TABLE IF NOT EXISTS users (
          id uuid PRIMARY KEY,
          email text NOT NULL UNIQUE,
          observer_code text,
          aavso_profile jsonb,
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE IF NOT EXISTS auth_codes (
          id uuid PRIMARY KEY,
          email text NOT NULL,
          code_hash text NOT NULL,
          attempts integer NOT NULL DEFAULT 0,
          expires_at timestamptz NOT NULL,
          consumed_at timestamptz,
          created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS auth_codes_email_created_idx
          ON auth_codes (email, created_at DESC);

        CREATE TABLE IF NOT EXISTS sessions (
          token_hash text PRIMARY KEY,
          user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          expires_at timestamptz NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS sessions_user_idx ON sessions (user_id);

        CREATE TABLE IF NOT EXISTS jobs (
          id uuid PRIMARY KEY,
          user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          source_name text NOT NULL,
          source_size bigint NOT NULL DEFAULT 0,
          checksum_sha256 text,
          state text NOT NULL,
          progress integer NOT NULL DEFAULT 0,
          message text NOT NULL DEFAULT '',
          target text,
          telescope text,
          observed_at text,
          frame_count integer,
          artifacts jsonb NOT NULL DEFAULT '[]'::jsonb,
          quality jsonb,
          submission jsonb,
          error text,
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS jobs_user_created_idx
          ON jobs (user_id, created_at DESC);
        ALTER TABLE jobs ADD COLUMN IF NOT EXISTS quality jsonb;
        ALTER TABLE jobs ADD COLUMN IF NOT EXISTS submission jsonb;

        CREATE TABLE IF NOT EXISTS submission_attempts (
          id uuid PRIMARY KEY,
          user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          job_id uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
          result text NOT NULL DEFAULT 'started',
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS submission_attempts_user_created_idx
          ON submission_attempts (user_id, created_at DESC);
      `)
      .then(() => undefined)
      .catch((error) => {
        global.__exoRelaySchemaReady = undefined;
        throw error;
      });
  }
  return global.__exoRelaySchemaReady;
}

export async function query<T extends QueryResultRow>(text: string, values: unknown[] = []) {
  await ensureSchema();
  return pool().query<T>(text, values);
}
